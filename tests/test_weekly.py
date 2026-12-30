from pathlib import Path
from types import SimpleNamespace as NS
from tempfile import TemporaryDirectory
from unittest import TestCase, main
import time
import yaml
import numpy as np
from zzz_task_dashboard.weekly import Ledger, Week, APPS, Snapshot
from zzz_task_dashboard.weekly_capture import HollowObserver, read_merit, read_score
from one_dragon.utils import os_utils


class WeeklyTests(TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ledger = Ledger(self.root)
        self.day = "20261230"
        self.w = Week.from_day(1, self.day)
        self.rec = self.root / "config/01/app_run_record"
        self.rec.mkdir(parents=True)

    def put(self, index: int, **values: object) -> None:
        row = {"dt": self.day}
        row.update(values)
        (self.rec / (APPS[index] + ".yml")).write_text(
            yaml.safe_dump(row), encoding="utf-8"
        )

    def snap(self) -> Snapshot:
        return self.ledger.read(self.root, 1, self.day)

    def test_week_and_caps(self) -> None:
        self.put(0, weekly_run_times=7, bounty_commission_complete=True)
        self.put(1, weekly_run_times=1, no_eval_point=True)
        self.put(2, dt="20261227", period_reward_complete=True)
        self.assertEqual([m.value for m in self.snap().metrics], [900, 24, 8000])
        self.assertEqual(self.ledger.read(self.root, 1, "20270103").runs, (7, 1, 0))
        for idx, day in ((1, "20270104"), (2, self.day)):
            self.assertTrue(
                all(
                    m.value is None
                    for m in self.ledger.read(self.root, idx, day).metrics
                )
            )

    def test_manual_and_duplicates(self) -> None:
        self.put(0, weekly_run_times=1)
        for n in (80, 80, 95):
            self.ledger.observe(self.w, "a", "merit", n)
        self.assertEqual(self.snap().metrics[0].value, 80)
        self.ledger.correct(self.snap(), {0: 300, 1: 7, 2: 2000})
        self.ledger.observe(self.w, "b", "merit", 80)
        self.ledger.observe(self.w, "b", "bounty", 4000)
        self.put(0, weekly_run_times=2)
        self.assertEqual([m.value for m in self.snap().metrics], [380, 10, 4000])
        self.put(2, no_eval_point=True)
        self.assertEqual(self.snap().metrics[0].value, 900)
        self.ledger.correct(self.snap(), {0: 510, 1: None})
        self.assertEqual([m.value for m in self.snap().metrics], [510, 6, 4000])
        self.ledger.correct(self.snap(), {0: None})
        self.assertEqual(self.snap().metrics[0].value, 900)
        with self.assertRaises(ValueError):
            self.ledger.correct(self.snap(), {0: 901})

    def test_partial_and_speed(self) -> None:
        self.put(2, daily_run_times=2, dt="20261229")
        self.assertEqual(self.snap().runs[2], 2)
        self.put(2, daily_run_times=3)
        self.assertEqual(self.snap().runs[2], 5)
        self.assertEqual(self.snap().runs[2], 5)
        observer = HollowObserver(NS(), self.ledger)
        observer.root = self.root
        for _ in range(2):
            observer.save_exit(1, self.day, APPS[2], 2)
        self.assertEqual(self.snap().metrics[1].value, 2)
        self.put(1, period_reward_complete=True)
        self.assertEqual(self.snap().metrics[1].value, 45)
        (self.rec / "lost_void.yml").write_text("[", encoding="utf-8")
        self.assertTrue(self.snap().warning)

    def test_observer(self) -> None:
        screen = np.zeros((120, 200, 3), dtype="uint8")
        area = NS(
            rect=NS(x1=0, y1=0, x2=200, y2=120),
            template_sub_dir="hollow",
            template_id="test",
            template_match_threshold=0.7,
        )
        hit = NS(center=NS(x=60, y=40), w=80, h=80)

        def num(x: int) -> NS:
            return NS(confidence=0.96, center=NS(x=x, y=93))

        numbers = {"225": [num(58)], "120": [num(155)]}
        ctx = NS(
            screen_loader=NS(get_area=lambda *a: area),
            tm=NS(match_template=lambda *a, **k: NS(max=hit)),
            ocr=NS(
                run_ocr=lambda part: numbers,
                run_ocr_single_line=lambda part: "4,000 / 8,000",
            ),
            controller=NS(max_screenshot_cnt=0, screenshot_history=[]),
            current_instance_idx=1,
            game_account_config=NS(game_refresh_hour_offset=4),
        )
        self.assertEqual(read_score(ctx, screen), 4000)
        self.assertEqual(read_merit(ctx, screen), 225)
        numbers["46"] = [num(62)]
        self.assertIsNone(read_merit(ctx, screen))
        del numbers["46"]
        observer = HollowObserver(ctx, self.ledger)
        event = NS(data=APPS[0])
        observer.start(event)
        self.assertEqual(ctx.controller.max_screenshot_cnt, 1)
        ctx.controller.screenshot_history.append(
            NS(image=screen, create_time=time.time())
        )
        for msg in (
            "交互后处理 返回状态 挑战结果-完成",
            "挑战结果处理完成 返回状态 按钮-完成",
            "挑战结果处理完成 返回状态 通关",
            "入口 -> 识别悬赏委托完成进度 返回状态 继续挑战",
        ):
            observer.handle_node("迷失之地 " + msg)
        observer.stop(event)
        observer.pool.shutdown(wait=True)
        self.assertEqual(ctx.controller.max_screenshot_cnt, 0)
        today = os_utils.get_dt(4)
        self.assertEqual(self.ledger.read(self.root, 1, today).totals, (225, 0, 4000))


if __name__ == "__main__":
    main(verbosity=2)
