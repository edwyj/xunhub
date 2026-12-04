import hashlib
import os


def desktop_instance_key(data_dir):
    path = os.path.normcase(os.path.abspath(data_dir))
    return hashlib.sha256(path.encode('utf-8')).hexdigest()


def signal_desktop_window_stop(data_dir):
    if os.name != 'nt':
        return
    try:
        import win32event
        event = win32event.OpenEvent(0x0002, False, rf'Local\XunHub.Window.Stop.{desktop_instance_key(data_dir)}')
        try:
            win32event.SetEvent(event)
        finally:
            event.Close()
    except Exception:
        # The window can already be closed, and runtime shutdown must continue.
        pass
