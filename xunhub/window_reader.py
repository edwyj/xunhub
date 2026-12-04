"""Experimental read-only UIA observer for explicitly opened chat windows.

No clicks, focus changes, scrolling, login or media downloads are performed.
UI runtime IDs are local cursors, never platform IDs or history guarantees.
"""
import argparse
import ctypes
import hashlib
import os
import sys
import time
from collections import deque
from pathlib import Path

from .config import ROOT, Settings
from .models import IncomingEvent
from .service import HubService
from .store import Store
from .qq_rows import extract_qq_rows


def collector_key(platform, chat):
    return platform + '-ui:' + hashlib.sha256(chat.encode()).hexdigest()[:16]


def build_ocr_event(chat, observation, evidence_id):
    return IncomingEvent(platform='wechat',
        source_id='wechat:' + hashlib.sha256(chat.encode()).hexdigest()[:16],
        source_name=chat, content=observation['content'][:20000], capture_method='wechat_ocr',
        completeness='partial',
        raw={'observation': 'window_ocr', 'ocr_kind': observation['kind'], 'evidence_id': evidence_id,
             'historical_sample': observation['kind'] != 'increment', 'sample_only': True,
             'platform_message_id_available': False})


def wait_for_stop(stop_file, seconds):
    deadline = time.monotonic() + seconds
    marker = Path(stop_file) if stop_file else None
    while True:
        if marker and marker.exists():
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(0.2, remaining))


class SnapshotCursor:
    def __init__(self):
        self.initialized = False
        self.seen = set()
        self.order = deque()

    def _new(self, rows, media=None):
        fresh = []
        for identity, text in rows:
            key = (str(identity), text, bool(media and identity in media))
            if key not in self.seen:
                if self.initialized:
                    fresh.append((str(identity), text))
                self.seen.add(key)
                self.order.append(key)
        while len(self.order) > 4096:
            self.seen.discard(self.order.popleft())
        self.initialized = True
        return fresh

    def new_rows(self, rows):
        return [text for _, text in self._new(rows)]

    def events(self, rows, chat, platform='wechat', media=None):
        result = []
        for identity, text in self._new(rows, media):
            attachments = [dict(kind='other', name='窗口中可见的附件（未读取）')] if media and identity in media else []
            result.append(IncomingEvent(platform=platform,
                source_id=f'{platform}:' + hashlib.sha256(chat.encode()).hexdigest()[:16],
                source_name=chat, message_id=None, sender='未知发送人', content=text[:20000],
                original_timestamp=None, capture_method='wechat_ui' if platform == 'wechat' else 'qq_ui',
                completeness='partial', attachments=attachments,
                raw={'observation': 'visible_ui_row', 'platform_message_id_available': False, 'sample_only': True}))
        return result


def _process_name(pid):
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    from ctypes import wintypes
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return ''
    try:
        buffer = ctypes.create_unicode_buffer(32768)
        length = wintypes.DWORD(len(buffer))
        if kernel.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(length)):
            return Path(buffer.value).name.lower()
        return ''
    finally:
        kernel.CloseHandle(handle)


def find_window(chat, platform):
    if os.name != 'nt':
        raise RuntimeError('界面读取需要Windows')
    from pywinauto import Desktop
    executables = {'wechat': {'weixin.exe', 'wechat.exe'}, 'qq': {'qq.exe'}}
    matches = []
    for window in Desktop(backend='uia').windows(title=chat):
        if _process_name(window.process_id()) in executables[platform]:
            matches.append(window)
    if len(matches) != 1:
        raise RuntimeError('请先在已登录的官方客户端中打开指定群的独立聊天窗口')
    return matches[0]


def read_rows(window, platform):
    if not window.is_visible():
        raise RuntimeError('目标窗口不可见，当前覆盖未知')
    if platform == 'qq':
        # Observed on QQNT 9.9.20: Electron message root, not a Qt List.
        lists = [child for child in window.descendants(control_type='Group')
                 if child.element_info.automation_id == 'ml-root']
    else:
        lists = [child for child in window.descendants(control_type='List')
                 if child.window_text() in ('消息', 'Messages', '訊息')]
    if len(lists) != 1:
        raise RuntimeError('当前消息列表控件尚不可读，不能判断没有消息')
    if platform == 'qq':
        return extract_qq_rows(lists[0])
    rows, media = [], set()
    for item in lists[0].children(control_type='Group' if platform == 'qq' else 'ListItem'):
        identity = str(tuple(item.element_info.runtime_id))
        class_name = item.class_name()
        if class_name in ('mmui::ChatItemView', 'mmui::ChatSystemInfoItemView'):
            continue
        text = item.window_text()
        if text or 'Bubble' in class_name:
            rows.append((identity, text))
            if 'Bubble' in class_name and class_name != 'mmui::ChatTextItemView':
                media.add(identity)
    if not rows:
        raise RuntimeError('未获得可核对的消息项，当前UI读取能力未知')
    return rows, media


def main():
    parser = argparse.ArgumentParser(description='只读观察已打开的独立聊天窗口（实验性，非完整采集）')
    parser.add_argument('platform', choices=['wechat', 'qq'])
    parser.add_argument('--chat', required=True)
    parser.add_argument('--config', default=None)
    parser.add_argument('--data-dir', default=str(ROOT / 'data'))
    parser.add_argument('--run', action='store_true', help='明确启动选定窗口的读取；默认只检查窗口元数据')
    parser.add_argument('--sample', action='store_true', help='仅保存当前可见行作历史样本，不产生即时提醒')
    parser.add_argument('--duration', type=float, default=None, help='有界验证的持续秒数')
    parser.add_argument('--interval', type=float, default=2)
    parser.add_argument('--stop-file', default=None, help='受管运行的停止标记，仅用于本地运行器')
    args = parser.parse_args()
    settings = Settings.load(args.config)
    allowed = settings.wechat_chats if args.platform == 'wechat' else settings.qq_group_names + list(settings.qq_groups.values())
    if args.chat not in allowed or args.interval < 1 or (args.duration is not None and args.duration < 1):
        parser.error('会话必须在本机白名单中，轮询间隔至少1秒')
    store = Store(Path(args.data_dir) / 'xunhub.sqlite3')
    hub, cursor = HubService(store), SnapshotCursor()
    key = collector_key(args.platform, args.chat)
    ocr = None
    failure_detail = '未找到指定独立窗口或UI不可读，当前覆盖未知'
    try:
        if wait_for_stop(args.stop_file, 0):
            store.collector_state(key, 'stopped', '读取已停止，当前覆盖未知')
            return
        title = settings.window_titles.get(args.platform, {}).get(args.chat, args.chat)
        window = find_window(title, args.platform)
        if not args.run and not args.sample:
            print('找到指定客户端的独立窗口；仅核对元数据，尚未读取或保存消息。')
            return
        region = settings.wechat_ocr_regions.get(args.chat) if args.platform == 'wechat' else None
        if region:
            from .window_ocr import WindowsOCRReader
            from .ocr_cursor import OCRCursor
            ocr = WindowsOCRReader(args.data_dir, crop=region.crop)
            ocr_cursor = OCRCursor()
            failure_detail = '本地窗口OCR不可读或超时，当前覆盖未知；不会改用整屏或操作客户端'
        if args.sample and not ocr:
            rows, media = read_rows(window, args.platform)
            cursor.new_rows([])
            for event in cursor.events(rows, args.chat, args.platform, media):
                event.raw['historical_sample'] = True
                hub.ingest(event)
            store.collector_state(key, 'stopped', '仅采集可见历史样本，未开始实时监听')
            print(f'已保存{len(rows)}条可见历史观察；发送时间/发送者未知，不代表实时采集通过。')
            return
        print('已启动只读实验；首屏作基线，历史、锁屏和离线覆盖均未知。按Ctrl+C结束。')
        started = time.monotonic()
        while True:
            if wait_for_stop(args.stop_file, 0):
                store.collector_state(key, 'stopped', '读取已停止，停止期间覆盖未知')
                return
            if ocr:
                window = find_window(title, args.platform)
                rectangle = window.rectangle()
                if (rectangle.width(), rectangle.height()) != region.window_size:
                    failure_detail = '窗口尺寸已改变，截图消息区需要重新校准；当前覆盖未知'
                    raise RuntimeError('窗口尺寸与OCR校准不一致')
                frame = ocr.read(window)
                observation = ocr_cursor.observe(frame['text'])
                if observation['kind'] != 'unchanged' and observation['content']:
                    if not (observation['kind'] == 'baseline' and store.has_evidence(frame['evidence_id'])):
                        event = build_ocr_event(args.chat, observation, frame['evidence_id'])
                        hub.ingest(event)
                if args.sample:
                    store.collector_state(key, 'stopped', '仅保存窗口局部OCR历史样本，尚未验证实时采集')
                    print('已保存本地窗口OCR样本；需对照截图核对，不能据此认定实时采集可靠。')
                    return
                store.collector_state(key, 'receiving', '正在本地识别指定窗口的校准消息区；OCR待核对，最小化/尺寸改变/离线可能漏采')
            else:
                rows, media = read_rows(window, args.platform)
                for event in cursor.events(rows, args.chat, args.platform, media):
                    hub.ingest(event)
                store.collector_state(key, 'receiving', '正在读取指定已加载消息行；新观察不等于新到消息，仅保留待核对，不发即时提醒')
            if args.duration is not None and time.monotonic() - started >= args.duration:
                store.collector_state(key, 'stopped', '有界界面读取已结束，停止期间覆盖未知')
                print('有界观察已结束。')
                return
            if wait_for_stop(args.stop_file, args.interval):
                store.collector_state(key, 'stopped', '读取已停止，停止期间覆盖未知')
                return
    except KeyboardInterrupt:
        store.collector_state(key, 'stopped', '界面读取已停止，停止期间可能漏采')
        print('已停止。')
    except Exception:
        store.collector_state(key, 'unreadable', failure_detail)
        print('未完成读取：请核对客户端登录和指定独立窗口。当前不保证采集可用。', file=sys.stderr)
        sys.exit(1)
    finally:
        if ocr:
            ocr.close()


if __name__ == '__main__':
    main()
