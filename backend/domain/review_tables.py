from sqlalchemy import CheckConstraint, Column, Float, ForeignKey, Integer, JSON, String, Table, UniqueConstraint
from core.db import metadata

# 影像读数复盘单：一个差错结案后可有一张复盘单，重复提交不新增
review_jobs = Table(
    'image_review_jobs', metadata,
    Column('code', String(26), primary_key=True),
    Column('issue_code', String(26), ForeignKey('custody_discrepancies.code'), nullable=False, unique=True),
    Column('frame_code', String(22), ForeignKey('count_frames.code'), nullable=False),
    Column('model_name', String(48)),
    # running/ready：原票模型仍可复现；unavailable：旧单找不回原模型，标明查不了
    Column('state', String(16), nullable=False, default='running'),
    Column('total_cells', Integer, nullable=False),
    Column('scanned_cells', Integer, nullable=False, default=0),
    Column('cursor_covered', Integer, nullable=False, default=0),
    Column('cursor_blur', Integer, nullable=False, default=0),
    Column('cursor_overlap', Integer, nullable=False, default=0),
    Column('ranges', JSON, nullable=False),
    Column('fixed', JSON, nullable=False),
    Column('unavailable_reason', String(160)),
    Column('created_by', String(80), nullable=False),
    CheckConstraint("state IN ('running','ready','unavailable')"),
    CheckConstraint('scanned_cells >= 0 AND total_cells >= 0'),
    CheckConstraint('cursor_covered >= 0 AND cursor_blur >= 0 AND cursor_overlap >= 0'),
)

# 复盘结论：每个能拿第一（含并列）的类别保留一组可复现的两位小数读数
review_findings = Table(
    'image_review_findings', metadata,
    Column('id', Integer, primary_key=True, autoincrement=True),
    Column('job_code', String(26), ForeignKey('image_review_jobs.code'), nullable=False),
    Column('segment', String(18), nullable=False),
    Column('covered_ratio', Float, nullable=False),
    Column('blur_share', Float, nullable=False),
    Column('edge_overlap', Float, nullable=False),
    Column('votes', JSON, nullable=False),
    Column('tied', Integer, nullable=False, default=0),
    Column('found_at_cell', Integer, nullable=False),
    UniqueConstraint('job_code', 'segment'),
)
