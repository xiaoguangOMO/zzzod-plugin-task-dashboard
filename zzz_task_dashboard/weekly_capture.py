"""旁听一条龙已有的运行事件。只读取结算时的临时画面，不发起截图或游戏操作。"""

from __future__ import annotations

import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from one_dragon.base.operation.application_base import ApplicationEventId
from one_dragon.base.operation.context_app_setting_refresh_event import ContextPluginRefreshEvent
from one_dragon.utils import os_utils
from one_dragon.utils.log_utils import log

from .const import APP_ID
from .weekly import APPS, Ledger, Week, _record


def read_score(ctx: Any, image: Any) -> int | None:
    area = ctx.screen_loader.get_area('迷失之地-入口', '区域-悬赏委托-进度')
    r = area.rect
    text = ctx.ocr.run_ocr_single_line(image[r.y1:r.y2, r.x1:r.x2])
    found = re.fullmatch(r'(\d{1,4})[/／]8000', re.sub(r'[,，\s]', '', text))
    if found and int(found[1]) <= 8000:
        return int(found[1])
    return None


def read_merit(ctx: Any, image: Any) -> int | None:
    """只取零号业绩图标对应列的单一数字，位置或数量有歧义时放弃。"""
    area = ctx.screen_loader.get_area('迷失之地-挑战结果', '奖励-零号业绩')
    r = area.rect
    crop = image[r.y1:r.y2, r.x1:r.x2].copy()
    hit = ctx.tm.match_template(crop, area.template_sub_dir, area.template_id,
                                threshold=area.template_match_threshold).max
    if hit is None:
        return None
    values = set()
    for text, matches in ctx.ocr.run_ocr(crop).items():
        amount = re.fullmatch(r'[xX×+]?([1-9]\d{0,2})', text.strip())
        if not amount or int(amount[1]) > 900:
            continue
        for number in matches:
            if (number.confidence >= 0.8 and abs(number.center.x - hit.center.x) <= hit.w * 0.6
                    and hit.h * 0.22 < number.center.y - hit.center.y < hit.h * 1.25):
                values.add(int(amount[1]))
    return next(iter(values)) if len(values) == 1 else None


class HollowObserver(logging.Handler):
    """原程序只广播任务开始和结束。用节点日志定位有用的结算帧。"""

    def __init__(self, ctx: Any, ledger: Ledger) -> None:
        super().__init__(logging.INFO)
        self.ctx = ctx
        self.ledger = ledger
        self.root = Path(os_utils.get_work_dir())
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='看板周进度')
        self.active = ''
        self.index = 0
        self.offset = 0
        self.controller: Any = None
        self.owns_cache = False
        self.floors = 0
        self.token = ''
        self.closed_for_reload = False

    def start(self, event: Any) -> None:
        if event.data not in APPS or self.closed_for_reload:
            return
        try:
            self.release_cache()
            self.index = self.ctx.current_instance_idx
            self.offset = self.ctx.game_account_config.game_refresh_hour_offset
            self.floors = 0
            self.token = ''
            if event.data == APPS[0]:
                self.controller = self.ctx.controller
                if self.controller.max_screenshot_cnt == 0:
                    self.controller.max_screenshot_cnt = 1
                    self.owns_cache = True
            self.active = event.data
        except Exception:
            self.release_cache()
            log.warning('看板无法读取结算缓存，保留运行记录统计', exc_info=True)

    def release_cache(self) -> None:
        self.active = ''
        if self.owns_cache and self.controller is not None and self.controller.max_screenshot_cnt == 1:
            self.controller.max_screenshot_cnt = 0
            self.controller.screenshot_history.clear()
        self.controller = None
        self.owns_cache = False

    def stop(self, event: Any) -> None:
        if event.data != self.active:
            return
        self.release_cache()

    def on_refresh(self, event: Any) -> None:
        info = self.ctx.factory_manager.get_plugin_info(APP_ID)
        if info is None or info.plugin_dir != Path(__file__).parent:
            self.detach()

    def detach(self) -> None:
        self.closed_for_reload = True
        log.removeHandler(self)
        self.ctx.unlisten_all_event(self)
        self.release_cache()
        self.pool.shutdown(wait=False, cancel_futures=True)

    def emit(self, record: logging.LogRecord) -> None:
        if not self.active or record.filename != 'operation.py' or self.closed_for_reload:
            return
        try:
            self.handle_node(record.getMessage())
        except Exception:
            # 不能从日志分发器递归记日志，也不能让识别故障中断游戏。
            self.handleError(record)

    def handle_node(self, msg: str) -> None:
        if ' 返回状态 ' not in msg or self.ctx.current_instance_idx != self.index:
            return
        if self.active != APPS[0]:
            if '战斗结果-确定 -> 更新楼层信息 返回状态' in msg:
                self.floors = min(2, self.floors + 1)
            elif '空洞操作器' in msg and ' -> 离开空洞 返回状态' in msg:
                self.pool.submit(self.save_exit, self.index, os_utils.get_dt(self.offset),
                                 self.active, self.floors)
                self.floors = 0
            elif '空洞操作器' in msg and ' -> 通关-完成 返回状态' in msg:
                self.floors = 0
            return

        if '迷失之地' not in msg:
            return
        if ' -> 识别悬赏委托完成进度 返回状态' in msg:
            kind = 'bounty'
        elif msg.endswith(('返回状态 挑战结果-完成', '挑战结果处理完成 返回状态 按钮-完成')):
            kind = 'merit'
        elif msg.endswith('挑战结果处理完成 返回状态 通关'):
            self.token = ''
            return
        else:
            return
        if not self.controller.screenshot_history:
            return
        frame = self.controller.screenshot_history[-1]
        if time.time() - frame.create_time > 5:
            return
        week = Week.from_day(self.index, os_utils.get_dt(self.offset))
        if kind == 'merit' and not self.token:
            self.token = f'结算-{frame.create_time:.6f}'
        token = self.token if kind == 'merit' else f'委托-{frame.create_time:.6f}'
        self.pool.submit(self.recognize, week, token, kind, frame.image)

    def recognize(self, week: Week, token: str, kind: str, image: Any) -> None:
        try:
            func = read_merit if kind == 'merit' else read_score
            value = func(self.ctx, image)
            if value is not None:
                self.ledger.observe(week, token, kind, value)
        except Exception:
            log.warning('任务看板未能识别本次结算，未计入读数', exc_info=True)

    def save_exit(self, idx: int, day: str, app: str, floors: int) -> None:
        try:
            week = Week.from_day(idx, day)
            row = _record(self.root, week, app, day)
            count = row.get('daily_run_times', 0)
            if str(row.get('dt')) != day or not count:
                return
            if app == APPS[2]:
                self.ledger.observe(week, day, 'speed', count)
            for n in range(floors):
                self.ledger.observe(week, f'{app}-{day}-{count}-{n}', 'floor', 1)
        except Exception:
            log.warning('任务看板无法读取本次提前退出记录', exc_info=True)


def install_observer(ctx: Any, folder: Path) -> None:
    previous = getattr(ctx, '_zzz_dashboard_week_observer', None)
    if previous is not None:
        previous.detach()
    observer = HollowObserver(ctx, Ledger(folder))
    ctx.listen_event(ApplicationEventId.APPLICATION_START.value, observer.start)
    ctx.listen_event(ApplicationEventId.APPLICATION_STOP.value, observer.stop)
    ctx.listen_event(ContextPluginRefreshEvent.EVENT_ID, observer.on_refresh)
    log.addHandler(observer)
    ctx._zzz_dashboard_week_observer = observer
