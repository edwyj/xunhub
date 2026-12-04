"""Run the desktop shortcuts through the existing model controller and worker."""
from threading import Lock

from .notice_validity import CHINA


class DesktopDigestActions:
    def __init__(self, controller, digest, worker):
        self.controller = controller
        self.digest = digest
        self.worker = worker
        self._active = False
        self._lock = Lock()

    def start(self):
        self._active = True

    def stop(self):
        with self._lock:
            self._active = False

    def __call__(self):
        from .desktop_notify import TrayAction

        if not self._active:
            return ()
        state = self.controller.state()
        configured = state['configured']
        enabled = state['model_enabled']
        on_battery = state['battery_policy'] == 'keep_running'
        running = enabled and self.worker.status(self._today()) == 'running'
        return (
            TrayAction('本地模型' if configured else '本地模型（未配置）',
                       (lambda: self._set_enabled(not enabled)) if configured else None,
                       checked=enabled),
            TrayAction('电池供电时自动整理',
                       (lambda: self._set_battery(not on_battery)) if configured else None,
                       checked=on_battery),
            TrayAction('立即整理今日摘要（正在整理）' if running else '立即整理今日摘要',
                       self._refresh if configured and enabled and not running else None),
        )

    def _today(self):
        return self.digest.clock().astimezone(CHINA).date().isoformat()

    def _set_enabled(self, enabled):
        with self._lock:
            if self._active:
                self.controller.apply({'model_enabled': enabled})
                return '本地模型已开启' if enabled else '本地模型已关闭'

    def _set_battery(self, enabled):
        with self._lock:
            if self._active:
                self.controller.apply({'battery_policy': 'keep_running' if enabled else 'defer_scheduled'})
                return '电池供电时自动整理' if enabled else '电池供电时暂缓自动整理'

    def _refresh(self):
        with self._lock:
            if self._active:
                if self.worker.request(self._today(), manual=True):
                    return '已安排整理今日摘要'
                return '暂时无法开始整理，请稍后再试'
