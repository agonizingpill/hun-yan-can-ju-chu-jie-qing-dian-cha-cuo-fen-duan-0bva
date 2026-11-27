"""影像读数复盘引擎。

差错结案后，复核员对盖面遮挡、模糊影像、盘沿重叠三个影像读数各给一个
两位小数范围，其余读数沿用原清点票。引擎按签单时记录的模型，遍历范围内
全部两位小数组合，找出所有能拿第一（含并列）的分段类别，每类保留一组
可复现的读数。

复盘可中断恢复：扫描进度按三维网格游标落库，恢复时从断点续扫，已找到的
类别读数照样保留。整张范围查完才给出复盘结论。
"""
from threading import Lock

from fastapi import HTTPException
from sqlalchemy import select

from core.audit import record
from core.db import transaction
from core import queueing
from domain import learning
from domain.evidence_tables import counts, issues
from domain.labels import IssueState
from domain.manifest import cases, placements
from domain.readback import one
from domain.review_tables import review_findings, review_jobs

IMAGE_FIELDS = ('covered_ratio', 'blur_share', 'edge_overlap')
STEP = 0.01
BATCH = 25000
MAX_CELLS = 5_000_000

# 同进程内串行推进同一张复盘单，避免恢复请求重复扫描
_engine_locks = {}
_engine_guard = Lock()


def _grid_points(spec):
    """把闭区间 [lo, hi] 展开成两位小数网格点，兼容表单对象与 JSON 字典。"""
    lo_value = spec.lo if hasattr(spec, 'lo') else spec['lo']
    hi_value = spec.hi if hasattr(spec, 'hi') else spec['hi']
    lo = round(round(float(lo_value) / STEP) * STEP, 2)
    hi = round(round(float(hi_value) / STEP) * STEP, 2)
    if lo > hi:
        raise HTTPException(422, '影像读数范围下限不能大于上限')
    return [round(lo + idx * STEP, 2) for idx in range(round((hi - lo) / STEP) + 1)]


def _cell_index(i, j, k, dims):
    """三维网格坐标到一维扫描序号（行优先，与断点推进顺序一致）。"""
    return (i * dims[1] + j) * dims[2] + k


def _index_coords(index, dims):
    """一维扫描序号还原三维网格坐标。"""
    i, rem = divmod(index, dims[1] * dims[2])
    j, k = divmod(rem, dims[2])
    return i, j, k


def _load_model(frame):
    """按原清点票记录的模型版本找回模型；找不回则标明查不了。"""
    recorded = frame.get('model_name')
    if not recorded:
        return None, '旧清点单未记录签单模型版本，原模型找不回'
    try:
        model, _ = learning.fitted()
    except Exception as exc:  # pragma: no cover - 模型装载兜底
        return None, f'签单模型无法装载：{exc}'
    if recorded != learning.MODEL:
        return None, f'原模型 {recorded} 与当前可复现模型 {learning.MODEL} 不一致'
    return model, None


def _base_features(frame, placement, case):
    """其余读数照旧：三段差额比与交接间隔沿用原清点票。"""
    capacity = case['capacity']
    out = placement['outbound_count']
    return [
        (capacity - out) / capacity,
        (out - frame['table_count']) / capacity,
        (frame['table_count'] - frame['return_count']) / capacity,
        None, None, None,
        frame['handoff_gap'],
    ]


def start(form, user):
    # 先校验范围本身，避免对同一差错重试时用非法输入短路掉校验
    ranges, total = {}, 1
    for name in IMAGE_FIELDS:
        points = _grid_points(form.ranges[name])
        ranges[name] = {'lo': points[0], 'hi': points[-1], 'points': len(points)}
        total *= len(points)
    if total > MAX_CELLS:
        raise HTTPException(422, '复盘范围组合过多，请缩小影像读数范围')

    with transaction() as conn:
        issue = one(conn, issues, form.issue_code)
        if issue['state'] != IssueState.RESOLVED:
            raise HTTPException(409, '差错结案后才能发起影像读数复盘')
        if issue['frame_code'] is None:
            raise HTTPException(409, '撞码解锁单没有清点影像票，无法复盘影像读数')
        existing = conn.execute(select(review_jobs).where(
            review_jobs.c.issue_code == issue['code'])).mappings().first()
        if existing is not None:
            # 重试同一份复盘不新增单
            return _fetch(conn, existing['code'])

        frame = one(conn, counts, issue['frame_code'])
        placement = one(conn, placements, issue['placement_code'])
        case = one(conn, cases, issue['case_code'])

        code = 'RVW-' + issue['code'][:22]
        fixed = _base_features(frame, placement, case)
        model, reason = _load_model(frame)
        if model is None:
            conn.execute(review_jobs.insert().values(
                code=code, issue_code=issue['code'], frame_code=frame['code'],
                model_name=frame.get('model_name'), state='unavailable', total_cells=total,
                ranges=ranges, fixed=fixed, unavailable_reason=reason, created_by=user['sub']))
            record(conn, user, f'review_unavailable:{code}')
            return _fetch(conn, code)

        conn.execute(review_jobs.insert().values(
            code=code, issue_code=issue['code'], frame_code=frame['code'],
            model_name=frame.get('model_name'), state='running', total_cells=total,
            ranges=ranges, fixed=fixed, created_by=user['sub']))
        record(conn, user, f'review_start:{code}')
        job_code = code
    # 扫描交给 worker 异步按断点推进，请求立即返回
    queueing.enqueue_review(job_code)
    return get(job_code)


def serve_once(code):
    """worker 入口：取一个复盘单并从断点续扫，整范围查完后落结论。"""
    try:
        _advance(code)
    finally:
        # 无论成功失败都从处理中队列移除，失败单保留 running，可由 resume 重新入队
        queueing.broker.lrem(f'{queueing.REVIEW_QUEUE}:processing', 1, code)


def _advance(code):
    """从断点续扫直到整张范围查完；并发调用由进程内锁串行化。"""
    with _engine_guard:
        lock = _engine_locks.setdefault(code, Lock())
    with lock:
        with transaction() as conn:
            job = one(conn, review_jobs, code, lock=True)
            if job['state'] != 'running':
                return
            frame = one(conn, counts, job['frame_code'])
            issue = one(conn, issues, job['issue_code'])
            placement = one(conn, placements, issue['placement_code'])
            case = one(conn, cases, issue['case_code'])
            base = _base_features(frame, placement, case)

            model, reason = _load_model(frame)
            if model is None:
                conn.execute(review_jobs.update().where(review_jobs.c.code == code).values(
                    state='unavailable', unavailable_reason=reason))
                return

            import numpy as np
            classes = list(model.classes_)
            grids = [_grid_points(job['ranges'][name]) for name in IMAGE_FIELDS]
            dims = [len(g) for g in grids]
            found = {row['segment'] for row in conn.execute(
                select(review_findings.c.segment).where(review_findings.c.job_code == code)).mappings()}

            i0, j0, k0 = job['cursor_covered'], job['cursor_blur'], job['cursor_overlap']
            total_cells = dims[0] * dims[1] * dims[2]
            if job['scanned_cells'] == 0:
                # 全新单：游标 (0,0,0) 是初始值而非已扫格，从第 0 格开始
                start_i = start_j = start_k = 0
                scanned = 0
            else:
                # 断点记录的是“已扫描的最后一格”，从其后一格续扫；扫描数按游标重算，
                # 不依赖历史累计值，保证中断恢复后既不漏格也不重复计数。
                resume_index = _cell_index(i0, j0, k0, dims) + 1
                if resume_index >= total_cells:
                    conn.execute(review_jobs.update().where(review_jobs.c.code == code).values(
                        state='ready', scanned_cells=total_cells,
                        cursor_covered=dims[0] - 1, cursor_blur=dims[1] - 1,
                        cursor_overlap=dims[2] - 1))
                    record(conn, {'sub': job['created_by']}, f'review_ready:{code}')
                    return
                start_i, start_j, start_k = _index_coords(resume_index, dims)
                scanned = resume_index
            buffer, points = [], []

            def persist_batch(end_i, end_j, end_k):
                nonlocal buffer, points
                if not buffer:
                    return
                proba = model.predict_proba(np.array(buffer, dtype=float))
                for probs, (point, coord) in zip(proba, points, strict=True):
                    top = probs.max()
                    winners = [classes[idx] for idx, value in enumerate(probs)
                               if abs(value - top) < 1e-12]
                    cell = _cell_index(coord[0], coord[1], coord[2], dims) + 1
                    for segment in winners:
                        if segment in found:
                            continue
                        conn.execute(review_findings.insert().values(
                            job_code=code, segment=segment,
                            covered_ratio=point[0], blur_share=point[1], edge_overlap=point[2],
                            votes={name: float(value) for name, value in zip(classes, probs, strict=True)},
                            tied=1 if len(winners) > 1 else 0, found_at_cell=cell))
                        found.add(segment)
                buffer, points = [], []
                conn.execute(review_jobs.update().where(review_jobs.c.code == code).values(
                    scanned_cells=scanned, cursor_covered=end_i, cursor_blur=end_j,
                    cursor_overlap=end_k))

            for i in range(start_i, dims[0]):
                j_begin = start_j if i == start_i else 0
                for j in range(j_begin, dims[1]):
                    k_begin = start_k if (i == start_i and j == j_begin) else 0
                    for k in range(k_begin, dims[2]):
                        point = (grids[0][i], grids[1][j], grids[2][k])
                        base[3], base[4], base[5] = point
                        buffer.append(list(base))
                        points.append((point, (i, j, k)))
                        scanned += 1
                        if len(buffer) >= BATCH:
                            persist_batch(i, j, k)
                    # 每个 blur 行结束落一次断点，中断后从断处接着查
                    persist_batch(i, j, dims[2] - 1)
            conn.execute(review_jobs.update().where(review_jobs.c.code == code).values(
                state='ready', scanned_cells=scanned, cursor_covered=dims[0] - 1,
                cursor_blur=dims[1] - 1, cursor_overlap=dims[2] - 1))
            record(conn, {'sub': job['created_by']}, f'review_ready:{code}')


def _fetch(conn, code):
    job = one(conn, review_jobs, code)
    findings = [dict(row) for row in conn.execute(
        select(review_findings).where(review_findings.c.job_code == code)
        .order_by(review_findings.c.segment)).mappings()]
    return {**job, 'findings': findings}


def get(code):
    with transaction() as conn:
        return _fetch(conn, code)


def list_all():
    with transaction() as conn:
        jobs = [dict(row) for row in conn.execute(
            select(review_jobs).order_by(review_jobs.c.code.desc()).limit(100)).mappings()]
        for job in jobs:
            job['findings'] = [dict(row) for row in conn.execute(
                select(review_findings).where(review_findings.c.job_code == job['code'])
                .order_by(review_findings.c.segment)).mappings()]
        return jobs


def resume(code, user):
    with transaction() as conn:
        job = one(conn, review_jobs, code)
        if job['state'] == 'unavailable':
            raise HTTPException(409, '旧单找不回原模型，该复盘标明查不了')
        if job['state'] == 'ready':
            return get(code)
        record(conn, user, f'review_resume:{code}')
    # 从断处接着查：仍交给 worker，按库里的游标续扫，已找到的结论保留
    queueing.enqueue_review(code)
    return get(code)
