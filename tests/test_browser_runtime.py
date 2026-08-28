"""owner 2026-06-23 报障: 打包件缺 Playwright chromium → 点更新秒报 "Executable doesn't exist"。
修=自带 chromium 缺失时回退系统 Edge/Chrome(Windows 必有 Edge), 实现 Lark/Ramp 抓取用户免装浏览器。"""

import costflow.services.browser_runtime as br


class _Chromium:
    def __init__(self, exe):
        self._exe = exe
        self.last = None

    @property
    def executable_path(self):
        return self._exe

    def launch_persistent_context(self, *args, **kwargs):
        self.last = (args, kwargs)
        return "CTX"


class _PW:
    def __init__(self, exe):
        self.chromium = _Chromium(exe)


def test_uses_bundled_chromium_when_present(tmp_path):
    exe = tmp_path / "chrome.exe"
    exe.write_text("x")
    assert br.resolve_chromium_channel(_PW(str(exe))) is None  # 自带在 → 不换 channel


def test_falls_back_to_edge_when_chromium_missing(monkeypatch):
    monkeypatch.setattr(br, "_any_exists", lambda paths: paths is br._EDGE_PATHS)
    assert br.resolve_chromium_channel(_PW(r"D:\nope.exe")) == "msedge"


def test_falls_back_to_chrome_when_only_chrome(monkeypatch):
    monkeypatch.setattr(br, "_any_exists", lambda paths: paths is br._CHROME_PATHS)
    assert br.resolve_chromium_channel(_PW(r"D:\nope.exe")) == "chrome"


def test_none_when_no_system_browser(monkeypatch):
    monkeypatch.setattr(br, "_any_exists", lambda paths: False)
    assert br.resolve_chromium_channel(_PW(r"D:\nope.exe")) is None  # 让其抛原始错误(真因可见)


def test_launch_injects_channel_when_chromium_missing(monkeypatch):
    monkeypatch.setattr(br, "resolve_chromium_channel", lambda pw: "msedge")
    pw = _PW(r"D:\nope.exe")
    br.launch_persistent(pw, user_data_dir="P", headless=True)
    assert pw.chromium.last[1].get("channel") == "msedge"
    assert pw.chromium.last[1].get("user_data_dir") == "P"  # 原参数透传


def test_launch_keeps_existing_edge_profile_on_edge(tmp_path, monkeypatch):
    profile = tmp_path / "profile"
    profile.mkdir()
    (profile / "Last Browser").write_text(br._EDGE_PATHS[0], encoding="utf-16-le")
    bundled = tmp_path / "bundled-chromium.exe"
    bundled.write_text("x")
    monkeypatch.setattr(br, "_any_exists", lambda paths: paths is br._EDGE_PATHS)

    pw = _PW(str(bundled))
    br.launch_persistent(pw, user_data_dir=profile, headless=False)

    assert pw.chromium.last[1].get("channel") == "msedge"
    assert pw.chromium.last[1].get("user_data_dir") == profile


def test_unrecognised_profile_browser_uses_normal_resolution(tmp_path, monkeypatch):
    profile = tmp_path / "profile"
    profile.mkdir()
    (profile / "Last Browser").write_text(
        r"D:\unknown-browser\browser.exe", encoding="utf-16-le"
    )
    monkeypatch.setattr(br, "resolve_chromium_channel", lambda pw: "chrome")

    pw = _PW(r"D:\nope.exe")
    br.launch_persistent(pw, user_data_dir=profile)

    assert pw.chromium.last[1].get("channel") == "chrome"


def test_launch_respects_explicit_channel(monkeypatch):
    # 调用方已显式传 channel(如 Ramp 的 'chrome') → 不覆盖。
    monkeypatch.setattr(br, "resolve_chromium_channel", lambda pw: "msedge")
    pw = _PW(r"D:\nope.exe")
    br.launch_persistent(pw, user_data_dir="P", channel="chrome")
    assert pw.chromium.last[1].get("channel") == "chrome"


def test_launch_no_channel_when_bundled_present(monkeypatch):
    monkeypatch.setattr(br, "resolve_chromium_channel", lambda pw: None)
    pw = _PW("x")
    br.launch_persistent(pw, user_data_dir="P")
    assert "channel" not in pw.chromium.last[1]  # 自带在 → 不注入 channel(行为不变)
