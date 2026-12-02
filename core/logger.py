import os
import sys
import logging
import threading
from pathlib import Path
from logging.handlers import RotatingFileHandler

_ROOT_LOGGER_NAME = "linux_ai_studio"
_CONFIGURED = False
_LOCK = threading.Lock()


def get_log_file_path() -> Path:
    cfg_base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    return cfg_base / "linux_ai_studio" / "app.log"


def setup_logging(level: int = logging.INFO, log_file: Path = None) -> logging.Logger:
    """Merkezi döngüsel dosya günlüğünü (RotatingFileHandler) tek seferde yapılandırır."""
    global _CONFIGURED
    root_logger = logging.getLogger(_ROOT_LOGGER_NAME)
    with _LOCK:
        if _CONFIGURED and log_file is None:
            return root_logger
        root_logger.setLevel(level)
        root_logger.propagate = False

        if log_file is not None:
            for h in list(root_logger.handlers):
                try:
                    h.close()
                except Exception:
                    pass
                root_logger.removeHandler(h)

        if not root_logger.handlers:
            target = Path(log_file) if log_file is not None else get_log_file_path()
            fmt = logging.Formatter(
                "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            )
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                fh = RotatingFileHandler(
                    str(target),
                    maxBytes=5 * 1024 * 1024,
                    backupCount=3,
                    encoding="utf-8",
                )
                fh.setLevel(level)
                fh.setFormatter(fmt)
                root_logger.addHandler(fh)
            except Exception:
                sh = logging.StreamHandler(sys.stderr)
                sh.setLevel(logging.WARNING)
                sh.setFormatter(fmt)
                root_logger.addHandler(sh)

        _CONFIGURED = True
        return root_logger


def get_logger(name: str = "") -> logging.Logger:
    setup_logging()
    if not name:
        return logging.getLogger(_ROOT_LOGGER_NAME)
    if name.startswith(_ROOT_LOGGER_NAME):
        return logging.getLogger(name)
    return logging.getLogger(f"{_ROOT_LOGGER_NAME}.{name}")


def install_global_excepthook() -> None:
    """Yakalanmamış ana iş parçacığı ve arka plan iş parçacığı hatalarını günlüğe kaydeder."""
    logger = get_logger("uncaught")
    orig_sys_hook = sys.excepthook
    orig_thread_hook = getattr(threading, "excepthook", None)

    def _sys_hook(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            orig_sys_hook(exc_type, exc_value, exc_tb)
            return
        logger.critical("Yakalanmamış istisna", exc_info=(exc_type, exc_value, exc_tb))
        orig_sys_hook(exc_type, exc_value, exc_tb)

    def _thread_hook(args):
        if issubclass(args.exc_type, SystemExit):
            return
        tname = getattr(args.thread, "name", "unknown")
        logger.error(
            "Arka plan iş parçacığında yakalanmamış istisna (%s)",
            tname,
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )
        if orig_thread_hook is not None:
            orig_thread_hook(args)

    sys.excepthook = _sys_hook
    if hasattr(threading, "excepthook"):
        threading.excepthook = _thread_hook
