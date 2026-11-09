"""Bounded, non-blocking display of the signed-in user's Lark avatar."""
from __future__ import annotations

from urllib.parse import urlsplit

from PyQt6.QtCore import QBuffer, QByteArray, QIODevice, QObject, QRectF, Qt, QUrl
from PyQt6.QtGui import QImageReader, QPainter, QPainterPath, QPixmap
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from .sidebar_icons import avatar_icon_pixmap

_MAX_BYTES = 512 * 1024


def allowed_avatar_url(value: str) -> bool:
    """Accept only credential-free HTTPS URLs on Lark's public image hosts."""
    try:
        url = urlsplit(value)
        host = (url.hostname or "").lower()
        return (url.scheme == "https" and not url.username and not url.password
                and url.port in (None, 443) and not url.fragment
                and any(host == suffix or host.endswith("." + suffix)
                        for suffix in ("larksuitecdn.com", "feishucdn.com", "larksuite.com", "feishu.cn")))
    except ValueError:
        return False


class UserAvatar(QObject):
    """Keep one in-memory avatar; account changes abort and invalidate old replies."""

    def __init__(self, parent, publish):
        super().__init__(parent)
        self._network = QNetworkAccessManager(self)
        self._publish = publish
        self._key = None
        self._reply = None
        self._pixmap = avatar_icon_pixmap(34)

    def set_user(self, user_id: str, url: str) -> None:
        key = (user_id, url)
        if key == self._key:
            self._publish(self._pixmap)
            return
        self._key = key
        previous, self._reply = self._reply, None
        if previous is not None:
            previous.abort()
        self._pixmap = avatar_icon_pixmap(34)
        self._publish(self._pixmap)
        if not user_id or user_id == "local" or not allowed_avatar_url(url):
            return
        request = QNetworkRequest(QUrl(url))
        request.setTransferTimeout(5000)
        request.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                             QNetworkRequest.RedirectPolicy.ManualRedirectPolicy)
        request.setAttribute(QNetworkRequest.Attribute.CookieLoadControlAttribute,
                             QNetworkRequest.LoadControl.Manual)
        request.setAttribute(QNetworkRequest.Attribute.CookieSaveControlAttribute,
                             QNetworkRequest.LoadControl.Manual)
        reply = self._network.get(request)
        self._reply = reply
        reply.downloadProgress.connect(
            lambda received, total: reply.abort() if max(received, total) > _MAX_BYTES else None)
        reply.finished.connect(lambda: self._finish(reply, key))

    def _finish(self, reply, key) -> None:
        try:
            if key != self._key or reply is not self._reply:
                return
            self._reply = None
            if (reply.error() != QNetworkReply.NetworkError.NoError
                    or reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute) != 200):
                return
            data = reply.readAll()
            if len(data) > _MAX_BYTES:
                return
            buffer = QBuffer()
            buffer.setData(QByteArray(data))
            buffer.open(QIODevice.OpenModeFlag.ReadOnly)
            reader = QImageReader(buffer)
            size = reader.size()
            if not size.isValid() or max(size.width(), size.height()) > 2048:
                return
            image = reader.read()
            if image.isNull():
                return
            source = QPixmap.fromImage(image).scaled(34, 34, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                                    Qt.TransformationMode.SmoothTransformation)
            result = QPixmap(34, 34)
            result.fill(Qt.GlobalColor.transparent)
            painter = QPainter(result)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            clip = QPainterPath()
            clip.addEllipse(QRectF(0, 0, 34, 34))
            painter.setClipPath(clip)
            painter.drawPixmap((34 - source.width()) // 2, (34 - source.height()) // 2, source)
            painter.end()
            self._pixmap = result
            self._publish(result)
        finally:
            reply.deleteLater()
