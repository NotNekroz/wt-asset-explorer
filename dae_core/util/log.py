"""Thread-safe logging helper for dae_core with GUI sink support."""

from os import path
import sys
import threading
from time import time

sys.path.append(path.dirname(path.dirname(path.abspath(__file__))))

from util.enums import *

startTime = time()
_tls = threading.local()

MUTED = False
sink = None


def getTime():
    return "%08.4f" % (time() - startTime)


def setMuted(value: bool):
    global MUTED
    MUTED = bool(value)


def setThreadMuted(value: bool):
    _tls.muted = bool(value)


def setSink(fn):
    global sink
    sink = fn


def _get_level() -> int:
    return getattr(_tls, "curLevel", 0)


def incrLevel(level: int = 0):
    cur = max(0, _get_level() + level)
    _tls.curLevel = cur
    _tls.levelStr = "    " * cur


def addLevel(level: int = 1):
    incrLevel(level)


def subLevel(level: int = 1):
    incrLevel(-level)


def getLevelStr():
    return getattr(_tls, "levelStr", "")


# Backward-compatible attribute for callers that read log.curLevel
curLevel = 0


def log(message: str, type: int = 0):
    if MUTED or getattr(_tls, "muted", False):
        return

    if sink is not None:
        tag = "[D]" if type == LOG_DEBUG else "[E]" if type == LOG_ERROR else "[W]"
        sink(f"{getTime()} {tag} | {getLevelStr()}{message}", type)
        return

    tag = "[D]" if type == LOG_DEBUG else "[E]" if type == LOG_ERROR else "[W]"
    print(f"{getTime()} [{threading.current_thread().ident}] {tag} | {getLevelStr()}{message}")
