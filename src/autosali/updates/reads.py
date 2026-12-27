"""只重试可丢弃的远程读取。重试额度属于一次检查、下载或权限验证。"""

import errno
import re
import socket
import ssl
import subprocess
import time
from http.client import IncompleteRead

import httpx

from autosali.settings import Rejected

NETWORK = "GitHub 网络连接中断或暂时不可用，请稍后重试"
RATE = "GitHub 请求受限，请等待配额恢复后重新检查"
TLS = "无法验证 GitHub 的安全连接，请核对系统时间、证书和网络设置"
ACCESS = "GitHub 仓库不可读，请核对 Git HTTPS 授权及 GitHub CLI 登录账户"
CHANGED = "远程版本或摘要已变更，请重新检查并确认新版本"
DELAYS = (0.5, 1.5)


class ReadError(Rejected):
    """已脱敏的传输错误，不能改写成发布物或版本错误。"""


class RetryableReadError(ReadError):
    """限次只读重试已用完，未进入安装或状态切换。"""


class PartialUnsupported(ReadError):
    """服务器或 Git 明确不支持按对象获取，可改用完整读取。"""


class InterruptedRead(Exception):
    """暂时断连或有明确传输短缺。不得用于校验或安装异常。"""


def check_status(code, headers):
    """在授权请求或普通 GET 中区分限流、暂时不可用与其他响应。"""
    if code == 429 or (code == 403 and headers.get("X-RateLimit-Remaining") == "0"):
        raise ReadError(RATE)
    if code >= 400 and headers.get("Retry-After") is not None:
        raise ReadError(RATE if code == 403 else NETWORK)
    if code in (408, 500, 502, 503, 504):
        raise InterruptedRead


def _transport(exc):
    """只识别传输错误。证书、协议和未分类的系统错误绝不自动重试。"""
    if isinstance(exc, (ssl.SSLEOFError, ssl.SSLSyscallError)):
        return True
    if isinstance(exc, ssl.SSLError):
        if exc.errno in (ssl.SSL_ERROR_EOF, ssl.SSL_ERROR_SYSCALL):
            return True
        raise ReadError(TLS) from None
    if isinstance(exc, httpx.HTTPError):
        cause = exc.__cause__
        while cause is not None:
            if isinstance(cause, ssl.SSLError):
                return _transport(cause)
            cause = cause.__cause__
        if (
            "certificate verify failed" in str(exc).lower()
            or "certificate_verify_failed" in str(exc).lower()
        ):
            raise ReadError(TLS) from None
        if isinstance(exc, httpx.RemoteProtocolError):
            return bool(re.search(r"disconnect|closed|incomplete|eof", str(exc), re.IGNORECASE))
        return isinstance(exc, (httpx.TimeoutException, httpx.NetworkError))
    return isinstance(
        exc, (ConnectionError, TimeoutError, IncompleteRead, EOFError, subprocess.TimeoutExpired)
    ) or (
        isinstance(exc, OSError)
        and exc.errno
        in {
            errno.ETIMEDOUT,
            errno.ENETUNREACH,
            errno.EHOSTUNREACH,
            errno.ENETDOWN,
            socket.EAI_AGAIN,
        }
    )


def command_failure(exc):
    """仅解析固定的本机 CLI 错误特征，诊断文字、URL 和请求信息均不外传。"""
    message = (exc.stderr or b"")[-8192:].lower()
    if b"couldn't find remote ref refs/tags/" in message:
        raise ReadError("尚未找到本版的发布标签和发布摘要，请稍后重新检查") from None
    if re.search(rb"certificate|public key does not match|unknown ca", message):
        raise ReadError(TLS) from None
    if re.search(rb"rate limit|http 429|error: 429", message):
        raise ReadError(RATE) from None
    if re.search(
        rb"authentication failed|could not read (username|password)|repository not found|"
        rb"permission denied|(?:http |error: )(401|403|404)\b",
        message,
    ):
        raise ReadError(ACCESS) from None
    if re.search(
        rb"ssl_error_syscall|\beof\b|unexpected disconnect|connection reset|timed out|"
        rb"failed to connect|could not resolve host|empty reply|gnutls recv error|"
        rb"connection was aborted|connection closed|broken pipe|operation too slow|"
        rb"curl (16|18|28|52|55|56|92)\b|(?:http |error: )(408|500|502|503|504)\b",
        message,
    ):
        raise InterruptedRead from None
    if re.search(
        rb"unadvertised object|not our ref|does not support filter|"
        rb"unknown (?:option|switch) .?(?:filter|no-write-fetch-head)|"
        rb"unknown fetch negotiation algorithm",
        message,
    ):
        raise PartialUnsupported("Git 不支持按文件下载") from None
    raise ReadError(
        "GitHub 读取未完成，请核对网络和本机 Git 工具，或使用已核实的本机 ZIP"
    ) from None


class ReadBudget:
    def __init__(self, progress=None):
        self.end = time.monotonic() + 90
        self.retries = 0
        self.progress = progress

    def remaining(self):
        seconds = self.end - time.monotonic()
        if seconds <= 0:
            raise RetryableReadError(NETWORK)
        return seconds

    def read(self, request, *, timeout=15):
        """每次由调用方重建独立请求，最多三次。一次操作总计最多补读四次。"""
        for attempt in range(len(DELAYS) + 1):
            seconds = min(timeout, self.remaining())
            try:
                result = request(seconds)
                self.remaining()
                return result
            except InterruptedRead:
                pass
            except (
                OSError,
                EOFError,
                IncompleteRead,
                httpx.HTTPError,
                subprocess.TimeoutExpired,
            ) as exc:
                if not _transport(exc):
                    raise ReadError(NETWORK) from None
            if attempt == len(DELAYS) or self.retries >= 4:
                break
            delay = DELAYS[attempt]
            if self.remaining() <= delay:
                break
            self.retries += 1
            if self.progress:
                self.progress(f"连接暂时中断，正在重新读取 GitHub 数据（第 {attempt + 2}/3 次）")
            time.sleep(delay)
        raise RetryableReadError(NETWORK)
