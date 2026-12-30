from one_dragon.base.operation.application.application_config import ApplicationConfig
from one_dragon.base.operation.application.application_factory import ApplicationFactory
from zzz_od.context.zzz_context import ZContext

from . import const
from .app import TaskDashboardApp


class TaskDashboardFactory(ApplicationFactory):

    def __init__(self, ctx: ZContext):
        ApplicationFactory.__init__(self, const)
        self.ctx: ZContext = ctx
        try:
            from .weekly_capture import install_observer
            install_observer(ctx, self.data_dir)
        except Exception:
            from one_dragon.utils.log_utils import log
            log.warning('无法挂接周进度识别，改用运行记录', exc_info=True)

    def create_config(self, instance_idx: int, group_id: str) -> ApplicationConfig:
        return ApplicationConfig(const.APP_ID, instance_idx, group_id)

    def create_application(self, instance_idx: int, group_id: str) -> TaskDashboardApp:
        return TaskDashboardApp(self.ctx, instance_idx, group_id)
