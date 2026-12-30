"""任务看板内嵌的零号空洞周进度。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtWidgets import (
    QDialog, QFormLayout, QHBoxLayout, QMessageBox, QProgressBar, QVBoxLayout, QWidget,
)
from qfluentwidgets import (
    BodyLabel, CaptionLabel, CardWidget, ComboBox, PrimaryPushButton,
    PushButton, SpinBox, StrongBodyLabel, isDarkTheme,
)

from one_dragon.base.config.game_account_config import GameAccountConfig
from one_dragon.utils import os_utils
from one_dragon.utils.log_utils import log

from .const import APP_ID
from .weekly import CAPS, LABELS, Ledger, Metric, Snapshot, Week


class CorrectionDialog(QDialog):
    def __init__(self, snap: Snapshot, name: str, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle('校准本周进度')
        self.setMinimumWidth(420)
        box = QVBoxLayout(self)
        box.setContentsMargins(22, 20, 22, 18)
        box.setSpacing(14)
        box.addWidget(StrongBodyLabel(f'{name}  ·  本周进度校准', self))
        tip = BodyLabel('填写游戏中的本周累计值。业绩只计副本所得，不含悬赏。'
                        '保存后继续累计，仅影响当前账号的看板。', self)
        tip.setWordWrap(True)
        box.addWidget(tip)
        form = QFormLayout()
        self.inputs: list[SpinBox] = []
        self.changes: dict[int, int | None] = {}
        for i, (title, cap) in enumerate(zip(LABELS, CAPS)):
            field = SpinBox(self)
            field.setRange(-1, cap)
            field.setSpecialValueText('自动')
            field.setValue(snap.metrics[i].value if snap.metrics[i].value is not None else -1)
            field.setSuffix(f' / {cap}')
            field.valueChanged.connect(lambda n, key=i: self.changed(key, n))
            form.addRow(title, field)
            self.inputs.append(field)
        box.addLayout(form)
        box.addWidget(CaptionLabel('调到 −1 显示“自动”，可取消该项校准。', self))
        buttons = QHBoxLayout()
        reset = PushButton('全部恢复自动', self)
        reset.clicked.connect(self.reset_fields)
        buttons.addWidget(reset)
        buttons.addStretch()
        cancel = PushButton('取消', self)
        cancel.clicked.connect(self.reject)
        save = PrimaryPushButton('保存', self)
        save.clicked.connect(self.accept)
        buttons.addWidget(cancel)
        buttons.addWidget(save)
        box.addLayout(buttons)

    def changed(self, index: int, number: int) -> None:
        self.changes[index] = number if number >= 0 else None

    def reset_fields(self) -> None:
        for field in self.inputs:
            field.setValue(-1)


class Gauge(QWidget):
    def __init__(self, number: int, parent: QWidget) -> None:
        super().__init__(parent)
        self.cap = CAPS[number]
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        top = QHBoxLayout()
        top.addWidget(BodyLabel(LABELS[number], self))
        top.addStretch()
        self.total = StrongBodyLabel(self)
        top.addWidget(self.total)
        layout.addLayout(top)
        self.bar = QProgressBar(self)
        self.bar.setRange(0, self.cap)
        self.bar.setFixedHeight(6)
        self.bar.setTextVisible(False)
        self.bar.setAccessibleName(LABELS[number])
        layout.addWidget(self.bar)
        self.note = CaptionLabel(self)
        layout.addWidget(self.note)

    def update_value(self, metric: Metric) -> None:
        value = metric.value
        complete = value == self.cap and metric.source not in ('估算', '已识别·可能不全')
        text = '—' if value is None else str(value)
        self.total.setText(f'{text} / {self.cap}')
        self.bar.setValue(value or 0)
        track = '#424851' if isDarkTheme() else '#dfe5ec'
        color = '#19966c' if complete else '#477bd4'
        self.bar.setStyleSheet(
            f'QProgressBar {{border: none; border-radius: 3px; background: {track};}}'
            f'QProgressBar::chunk {{border-radius: 3px; background: {color};}}'
        )
        note = {'脚本判满': '一条龙判定已满', '估算': '按层数估算'}.get(metric.source, metric.source)
        if value is not None:
            note = f'{value / self.cap:.0%}  ·  {note}'
        self.note.setText(note)
        self.setToolTip('按完整通关每局三层和已观察到的提前退出层数估算，可能有遗漏。'
                        if metric.source == '估算' else '以游戏内实际结算为准。未识别到的数值可以手动校准。')


class WeeklyPanel(CardWidget):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.ctx: Any = None
        self.ledger: Ledger | None = None
        self.snap: Snapshot | None = None
        self.accounts: list[tuple[int, str]] = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 10, 16, 10)
        layout.setSpacing(8)
        header = QHBoxLayout()
        header.addWidget(StrongBodyLabel('零号空洞 · 本周进度', self))
        self.dates = CaptionLabel(self)
        header.addWidget(self.dates)
        header.addStretch()
        self.account = ComboBox(self)
        self.account.setMaximumWidth(160)
        self.account.setToolTip('选择查看周进度的账号，不切换游戏账号')
        self.account.currentIndexChanged.connect(self.show_account)
        header.addWidget(self.account)
        self.adjust = PushButton('校准', self)
        self.adjust.clicked.connect(self.calibrate)
        header.addWidget(self.adjust)
        layout.addLayout(header)
        gauges = QHBoxLayout()
        gauges.setSpacing(26)
        self.gauges = [Gauge(i, self) for i in range(3)]
        for gauge in self.gauges:
            gauges.addWidget(gauge, 1)
        layout.addLayout(gauges)
        self.footer = CaptionLabel(self)
        self.footer.setWordWrap(True)
        layout.addWidget(self.footer)

    def refresh(self, ctx: Any, instances: list[Any]) -> None:
        accounts = [(i.idx, str(i.name)) for i in instances]
        self.setVisible(bool(accounts))
        if not accounts:
            return
        if ctx is not self.ctx or self.accounts != accounts:
            self.ctx = ctx
            self.accounts = accounts
            self.account.blockSignals(True)
            self.account.clear()
            current = getattr(ctx, 'current_instance_idx', None)
            for idx, name in accounts:
                self.account.addItem(name, userData=idx)
            self.account.setCurrentIndex(next((n for n, a in enumerate(accounts) if a[0] == current), 0))
            self.account.blockSignals(False)
        self.show_account()

    def show_account(self) -> None:
        index = self.account.currentIndex()
        if not 0 <= index < len(self.accounts):
            return
        instance = self.accounts[index][0]
        try:
            if self.ledger is None:
                self.ledger = Ledger(self.ctx.get_plugin_data_dir(APP_ID))
            offset = GameAccountConfig(instance).game_refresh_hour_offset
            self.snap = self.ledger.read(Path(os_utils.get_work_dir()), instance, os_utils.get_dt(offset))
            week = self.snap.week
            self.dates.setText(f'{week.monday[4:6]}/{week.monday[6:]} — '
                               f'{week.sunday[4:6]}/{week.sunday[6:]}')
            for gauge, metric in zip(self.gauges, self.snap.metrics):
                gauge.update_value(metric)
            lost, old, speed = self.snap.runs
            self.footer.setText(self.snap.warning or
                                f'迷失之地通关 {lost} 次　·　枯萎之都通关 {old} 次　·　业绩速刷已记录 {speed} 次')
            self.adjust.setEnabled(not self.snap.warning)
        except Exception:
            self.snap = None
            self.dates.clear()
            self.adjust.setEnabled(False)
            for gauge in self.gauges:
                gauge.update_value(Metric(None, '读取失败'))
            self.footer.setText('无法读取本周记录，请稍后刷新。')
            log.warning('任务看板读取周进度失败', exc_info=True)

    def calibrate(self) -> None:
        snap = self.snap
        if snap is None or self.ledger is None:
            return
        dialog = CorrectionDialog(snap, self.account.currentText(), self)
        try:
            if dialog.exec() == QDialog.DialogCode.Accepted and dialog.changes:
                idx = snap.week.instance
                today = os_utils.get_dt(GameAccountConfig(idx).game_refresh_hour_offset)
                if Week.from_day(idx, today) != snap.week:
                    QMessageBox.warning(self, '本周已更新', '请按新一周的数据重新校准。')
                    return
                self.ledger.correct(snap, dialog.changes)
        except Exception:
            log.warning('保存进度校准失败', exc_info=True)
            QMessageBox.warning(self, '校准未保存', '请检查插件数据目录是否可写。')
        finally:
            dialog.deleteLater()
            self.show_account()
