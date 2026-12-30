"""按实例和游戏周合并零号空洞记录，补录只影响看板。"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import yaml

APPS = ('lost_void', 'withered_domain', 'hollow_eval_speed')
CAPS = (900, 45, 8000)
LABELS = ('零号业绩', '周期奖励', '悬赏委托')


@dataclass(frozen=True)
class Metric:
    value: int | None
    source: str


@dataclass(frozen=True)
class Week:
    instance: int
    monday: str
    sunday: str

    @classmethod
    def from_day(cls, instance: int, day: str) -> Week:
        current = datetime.strptime(day, '%Y%m%d')
        start = current - timedelta(days=current.weekday())
        return cls(instance, start.strftime('%Y%m%d'),
                   (start + timedelta(days=6)).strftime('%Y%m%d'))

    @property
    def key(self) -> str:
        return f'{self.instance:02d}-{self.monday}'


@dataclass(frozen=True)
class Snapshot:
    week: Week
    metrics: tuple[Metric, ...]
    runs: tuple[int, int, int]
    totals: tuple[int, int, int]
    complete: tuple[bool, bool, bool]
    warning: str = ''


def _record(root: Path, week: Week, app: str, today: str) -> dict:
    path = root / 'config' / f'{week.instance:02d}' / 'app_run_record' / f'{app}.yml'
    if not path.is_file():
        return {}
    row = yaml.safe_load(path.read_bytes())
    if not isinstance(row, dict):
        raise ValueError('运行记录格式异常')
    dt = str(row.get('dt', ''))
    return row if week.monday <= dt <= today and len(dt) == 8 else {}


def _count(row: dict, key: str) -> int:
    n = row.get(key)
    return n if type(n) is int and n > 0 else 0


class Ledger:
    """插件私有账本。累计值和校准基线分开存，校准后仍能累加。"""

    def __init__(self, folder: Path) -> None:
        self.path = folder / 'hollow_week.sqlite3'
        with closing(self._connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS observation(
                    week TEXT, token TEXT, kind TEXT, value INTEGER,
                    PRIMARY KEY(week, token, kind));
                CREATE TABLE IF NOT EXISTS adjustment(
                    week TEXT, metric INTEGER, value INTEGER, baseline INTEGER, was_full INTEGER,
                    PRIMARY KEY(week, metric));
            """)

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path.as_posix(), timeout=1)

    def observe(self, week: Week, token: str, kind: str, value: int) -> None:
        limit = {'merit': 900, 'bounty': 8000, 'floor': 1, 'speed': 10000}
        if type(value) is not int or not 0 <= value <= limit[kind]:
            raise ValueError('结算值不在可用范围内')
        with closing(self._connect()) as db, db:
            # 同一局多帧只计一次。速刷每天保留进入次数的最大值。
            if kind == 'speed':
                db.execute('''INSERT INTO observation VALUES (?,?,?,?)
                    ON CONFLICT(week,token,kind) DO UPDATE SET value=max(value, excluded.value)''',
                           (week.key, token, kind, value))
            else:
                db.execute('INSERT OR IGNORE INTO observation VALUES (?,?,?,?)',
                           (week.key, token, kind, value))

    def correct(self, snap: Snapshot, changes: dict[int, int | None]) -> None:
        with closing(self._connect()) as db, db:
            for i, value in changes.items():
                if i not in range(3):
                    raise ValueError('未知进度项目')
                if value is None:
                    db.execute('DELETE FROM adjustment WHERE week=? AND metric=?',
                               (snap.week.key, i))
                elif type(value) is int and 0 <= value <= CAPS[i]:
                    db.execute('INSERT OR REPLACE INTO adjustment VALUES (?,?,?,?,?)',
                               (snap.week.key, i, value, snap.totals[i], snap.complete[i]))
                else:
                    raise ValueError('校准值超出范围')

    def read(self, root: Path, instance: int, today: str) -> Snapshot:
        week = Week.from_day(instance, today)
        records: list[dict] = []
        issues: list[str] = []
        for app in APPS:
            try:
                records.append(_record(root, week, app, today))
            except (OSError, ValueError, yaml.YAMLError):
                records.append({})
                issues.append('部分运行记录暂时不可读')
        lost, old, fast = records
        lost_count, old_count = (_count(row, 'weekly_run_times') for row in (lost, old))
        fast_day = _count(fast, 'daily_run_times')
        with closing(self._connect()) as db:
            totals = dict(db.execute(
                """SELECT kind, CASE WHEN kind='bounty' THEN max(value) ELSE sum(value) END
                   FROM observation WHERE week=? GROUP BY kind""", (week.key,)))
            if fast_day:
                seen = db.execute(
                    "SELECT value FROM observation WHERE week=? AND kind='speed' AND token=?",
                    (week.key, str(fast['dt']))).fetchone()
                if not seen or seen[0] < fast_day:
                    self.observe(week, str(fast['dt']), 'speed', fast_day)
                    totals['speed'] = totals.get('speed', 0) + fast_day - (seen[0] if seen else 0)
            changes = list(db.execute('SELECT metric,value,baseline,was_full FROM adjustment WHERE week=?',
                                      (week.key,)))
        # 完整通关按三层折算。提前退出仅计插件亲眼见到的过层，避免重复。
        layers = (lost_count + old_count) * 3 + totals.get('floor', 0)
        raw = (totals.get('merit', 0), layers, totals.get('bounty', 0))
        runs = (lost_count, old_count, totals.get('speed', 0))
        metrics = [
            Metric(min(raw[0], CAPS[0]), '已识别·可能不全') if 'merit' in totals else Metric(None, '暂无读数'),
            Metric(min(layers, CAPS[1]), '估算') if layers else Metric(None, '暂无记录'),
            Metric(raw[2], '画面识别') if 'bounty' in totals else Metric(None, '暂无读数'),
        ]
        complete = (lost.get('eval_point_complete') is True
                    or any(r.get('no_eval_point') is True for r in (old, fast)),
                    any(r.get('period_reward_complete') is True for r in records),
                    lost.get('bounty_commission_complete') is True)
        for i, full in enumerate(complete):
            if full:
                metrics[i] = Metric(CAPS[i], '脚本判满')
        for i, value, baseline, was_full in changes:
            delta = max(0, raw[i] - baseline)
            if i == 2 and delta:
                value = max(value, raw[i])
            elif i != 2:
                value += delta
            if complete[i] and not was_full:
                continue
            metrics[i] = Metric(min(CAPS[i], value), '校准后累计' if delta else '手动校准')
        return Snapshot(week, tuple(metrics), runs, raw, complete, ' · '.join(set(issues)))
