import {el} from '../dom.js';
import {room} from '../banquet-api.js';
import {reviewFields, reviewState, segments} from '../custody-state.js';
import {action, input} from '../forms.js';
import {status, titleBlock} from '../widgets.js';
import {pill} from '../components/pill.js';
import {probability} from '../components/probability.js';

const SELECTED_KEY = 'reviewCode';
const selectedCode = () => sessionStorage.getItem(SELECTED_KEY);
const selectJob = code => sessionStorage.setItem(SELECTED_KEY, code);
let timer = null;

// 差错页面保留原票比：复盘只读，不改写原清点单与原票投票
export async function reviews(root, role) {
  const queue = el('section', {class: 'ledger'});
  const panel = el('section', {class: 'action'});

  async function load(message) {
    const [jobs, issues, frames] = await Promise.all([
      room.reviews(), room.issues(), room.counts()]);
    const selectable = issues.filter(item => item.state === 'resolved' && item.frame_code);
    const ctx = {selectable, issues, frames};
    queue.replaceChildren(el('h2', {}, '影像读数复盘簿'),
      ...jobs.map(job => el('div', {class: 'tray'},
        el('button', {type: 'button', class: 'quiet',
          onclick: () => { selectJob(job.code); stopPolling(); draw(job, null, ctx); }}, job.code),
        ' ' + job.issue_code + ' · ', pill(reviewState, job.state))));
    if (!jobs.length) queue.append(status('结案差错发起复盘后，在这里查看进度与结论。'));
    const active = jobs.find(item => item.code === selectedCode()) || jobs[0];
    draw(active, message, ctx);
    // 仍在查的单自动轮询；整范围查完或标明查不了后停止
    if (active && active.state === 'running') schedulePoll();
  }

  function schedulePoll() {
    stopPolling();
    timer = setInterval(async () => {
      try { await load(); } catch { /* 下次轮询重试 */ }
    }, 1500);
  }
  function stopPolling() {
    if (timer) { clearInterval(timer); timer = null; }
  }

  function draw(job, note, ctx) {
    panel.replaceChildren(el('h2', {}, '影像读数复盘'), note ? status(note, 'ok') : null);
    if (job) renderJob(job);
    else renderStarter(ctx);
  }

  function renderStarter(ctx) {
    if (!ctx) return;
    const {selectable, frames} = ctx;
    if (role !== 'reviewer') { panel.append(status('只读账户可查看复盘，发起需复核员。')); return; }
    if (!selectable.length) { panel.append(status('还没有已结案的清点差额差错可复盘。')); return; }
    const options = selectable.map(item => {
      const frame = frames.find(f => f.code === item.frame_code);
      return [item.code, item.code + ' / ' + item.case_code + (frame ? ' · 原票 ' + frame.code : '')];
    });
    panel.append(
      el('p', {class: 'callout'}, '对遮挡、模糊、叠盘三个影像读数各填一个两位小数范围，'
        + '其余读数沿用原票；整张范围查完后给出能拿第一的分段。'),
      action('review-start', [
        el('label', {}, el('span', {}, '已结案差错'),
          el('select', {name: 'issue_code', required: ''},
            options.map(([value, text]) => el('option', {value}, text)))),
        ...Object.entries(reviewFields).map(([name, label]) =>
          el('fieldset', {class: 'range-box'}, el('legend', {}, label),
            el('div', {class: 'fields'},
              input(name + '_lo', '下限', {type: 'number', min: '0', max: '1', step: '.01', value: '0'}),
              input(name + '_hi', '上限', {type: 'number', min: '0', max: '1', step: '.01', value: '1'}))))
      ], '发起复盘', async form => {
        const ranges = {};
        for (const name of Object.keys(reviewFields)) {
          ranges[name] = {lo: Number(form.get(name + '_lo')), hi: Number(form.get(name + '_hi'))};
        }
        const created = await room.review({issue_code: form.get('issue_code'), ranges});
        selectJob(created.code);
        stopPolling();
        await load(created.state === 'unavailable' ? '原模型找不回，已标明查不了。' : '复盘已入队，正在按断点扫描。');
      }));
  }

  function renderJob(job) {
    const percent = job.total_cells ? Math.floor(job.scanned_cells / job.total_cells * 100) : 0;
    panel.append(
      el('p', {class: 'callout'}, job.issue_code + ' · 原票 ' + job.frame_code
        + ' · 模型 ' + (job.model_name || '未记录')),
      pill(reviewState, job.state),
      el('p', {class: 'mono'}, '范围 ' + describeRanges(job.ranges)
        + ' · 已查 ' + job.scanned_cells + ' / ' + job.total_cells + ' 格（' + percent + '%）'));
    if (job.state === 'unavailable') {
      stopPolling();
      panel.append(status(job.unavailable_reason || '旧单找不回原模型，查不了', 'error'));
      return;
    }
    if (job.state === 'running') {
      panel.append(status('复盘尚未查完整张范围，暂不下结论，可中断后从断处接着查。', ''));
      if (role === 'reviewer') {
        panel.append(action('review-resume', [], '从断处接着查', async () => {
          const updated = await room.resumeReview(job.code);
          selectJob(updated.code);
          await load('已重新入队，从断点续查。');
        }));
      }
      return;
    }
    stopPolling();
    // ready：整个范围查完才出复盘结论
    panel.append(el('h3', {}, '可拿第一的分段类别（含并列）'));
    if (!job.findings.length) {
      panel.append(status('整张范围内没有任何分段能拿第一。'));
      return;
    }
    panel.append(...job.findings.map(f => el('details', {class: 'ticket', open: ''},
      el('summary', {}, segments[f.segment] + (f.tied ? ' · 并列第一' : ' · 第一')),
      el('p', {class: 'mono'}, '复现读数：遮挡 ' + f.covered_ratio.toFixed(2)
        + ' · 模糊 ' + f.blur_share.toFixed(2) + ' · 叠盘 ' + f.edge_overlap.toFixed(2)
        + '（第 ' + f.found_at_cell + ' 格）'),
      probability(f.votes))));
    panel.append(el('p', {}, '每个类别给出一组可复现的两位小数读数；原票比保留在分段清点页，未被改写。'));
  }

  function describeRanges(ranges) {
    return Object.entries(reviewFields).map(([name, label]) =>
      label + ' ' + ranges[name].lo.toFixed(2) + '–' + ranges[name].hi.toFixed(2)).join(' / ');
  }

  root.replaceChildren(titleBlock('曼禾 · 影像读数复盘', '结案差错的影像灵敏度核查',
      '差错结案后，复核员给遮挡、模糊、叠盘各填一个两位小数范围，按签单时的模型找全可能拿第一（含并列）的分段；可中断续查，重试不新增单。'),
    el('div', {class: 'split'}, queue, panel));
  await load();
}
