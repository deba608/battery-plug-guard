"""Control of a Tapo plug through TP-Link's cloud, for when it is not on this network.

This is the unofficial API behind the Tapo app, so TP-Link can change it at any time.
Calls block; run them in a thread.
"""
from __future__ import annotations

import http.client
import json
import logging
import re
import ssl
import time
import urllib.parse
import uuid
from pathlib import Path

LOGIN_URL = "https://wap.tplinkcloud.com/"
CA_FILE = Path(__file__).resolve().parent / "assets" / "tplink-ca.pem"
REGIONS = {"ap-southeast-1": "aps1", "eu-west-1": "euw1", "us-east-1": "use1"}
MFA_REQUIRED = "-20677"
CREDENTIALS_REFUSED = ("-20601", "-20675")  # wrong email or password, account locked
TOKEN_EXPIRED = "-20651"
REQUEST_SECONDS = 10
CONFIRM_SECONDS = 15  # how long the plug may take to report a switch
ONLINE_CHECK_SECONDS = 300  # checking the device list on every read doubles cloud traffic
LOGIN_RETRY_SECONDS = 900
LINK_SECONDS = 20  # reuse a connection only this soon after its last reply


class CloudError(RuntimeError):
    pass


class CloudLoginError(CloudError):
    """TP-Link refused the login. Trying again at once could lock the account."""


class CloudTokenExpired(CloudError):
    pass


def bare_mac(value) -> str:
    return re.sub(r"[^0-9A-F]", "", str(value or "").upper())


def request(url: str, context: ssl.SSLContext, body: dict | None = None,
            headers: dict | None = None, method: str = "GET",
            link: http.client.HTTPSConnection | None = None) -> dict:
    """Send one request. Errors name only the host, because the URL can hold a token.

    A given link stays open for the next request unless this one fails.
    """
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    data = None if body is None else json.dumps(body).encode("utf-8")
    # Not urllib.request: it sends "Connection: close", and TP-Link's servers then never answer.
    keep = link is not None
    link = link or http.client.HTTPSConnection(host, timeout=REQUEST_SECONDS, context=context)
    done = False
    try:
        link.request(method, path, data, {"Content-Type": "application/json", **(headers or {})})
        reply = link.getresponse()
        text = reply.read()
        if reply.status == 401:
            raise CloudTokenExpired(f"{host} refused the token")
        if reply.status != 200:
            raise CloudError(f"{host} answered HTTP {reply.status}")
        answer = json.loads(text)
        done = True
    except (OSError, http.client.HTTPException, ValueError) as exc:
        raise CloudError(f"cannot read {host}: {type(exc).__name__}") from None
    finally:
        if not (keep and done):
            link.close()
    if not isinstance(answer, dict):
        raise CloudError(f"{host} sent an unexpected reply")
    return answer


def error_in(answer: dict) -> tuple[str, str] | None:
    """Return the error code and text. TP-Link puts them at the top level or in the result."""
    result = answer.get("result") or {}
    for code, text in ((answer.get("error_code"), answer.get("msg")),
                       (result.get("errorCode"), result.get("errorMsg"))):
        if str(code or 0) != "0":
            return str(code), str(text)
    return None


def region_of(device: dict) -> str:
    """Return the short region code, such as aps1.

    Only this code is taken from the reply, so the token can go to TP-Link hosts only.
    """
    name = str(device.get("deviceRegion") or "")
    if name in REGIONS:
        return REGIONS[name]
    host = urllib.parse.urlsplit(str(device.get("appServerUrl") or "")).hostname or ""
    match = re.fullmatch(r"(?:n-)?(aps1|euw1|use1|eu|us)-wap(?:-gw)?\.tplinkcloud\.com", host)
    if match:
        return {"eu": "euw1", "us": "use1"}.get(match[1], match[1])
    raise CloudError(f"unknown cloud region (region {name!r}, server {host!r})")


class CloudPlug:
    """The plug with this MAC address on this Tapo account."""

    def __init__(self, username: str, password: str, mac: str, logger: logging.Logger):
        self._username, self._password = username, password
        self._mac = bare_mac(mac)
        self._log = logger
        # The same for every run, so TP-Link does not see a new device each time.
        self._terminal = str(uuid.uuid5(uuid.NAMESPACE_OID, f"BatteryPlugGuard {self._mac}"))
        self._token = self._base = self._id = None
        self._login_error: CloudLoginError | None = None
        self._login_after = 0.0
        self._online_checked: float | None = None  # None: check on the first read, even just after boot
        self._link: http.client.HTTPSConnection | None = None
        self._link_used = 0.0

    # ---- session ----
    def _log_in(self) -> None:
        if self._login_error and time.monotonic() < self._login_after:
            raise self._login_error
        self._login_error = None
        answer = request(LOGIN_URL, ssl.create_default_context(), {"method": "login", "params": {
            "appType": "Tapo_Android",
            "cloudUserName": self._username,
            "cloudPassword": self._password,
            "terminalUUID": self._terminal,
        }}, method="POST")
        problem = error_in(answer)
        if problem:
            code, text = problem
            self._login_after = time.monotonic() + LOGIN_RETRY_SECONDS
            if code == MFA_REQUIRED:
                message = "cloud login needs two-step verification"
            elif code in CREDENTIALS_REFUSED:
                message = f"cloud login refused: {text} (code {code})"
            else:
                message = f"cloud login failed: {text} (code {code})"
            if code == MFA_REQUIRED or code in CREDENTIALS_REFUSED:
                self._login_after = float("inf")  # until the settings are saved again
            self._login_error = CloudLoginError(message)
            raise self._login_error
        token = (answer.get("result") or {}).get("token")
        if not token:
            raise CloudError("cloud login returned no token")
        self._find(token)
        self._token = token

    def _find(self, token: str) -> None:
        query = urllib.parse.urlencode({"token": token, "termID": self._terminal})
        answer = request(f"{LOGIN_URL}?{query}", ssl.create_default_context(),
                         {"method": "getDeviceList"}, method="POST")
        problem = error_in(answer)
        if problem:
            raise CloudError(f"cloud device list failed: {problem[1]} (code {problem[0]})")
        devices = (answer.get("result") or {}).get("deviceList") or []
        plugs = [d for d in devices if self._mac and bare_mac(d.get("deviceMac")) == self._mac]
        if len(plugs) != 1:
            raise CloudError("no device on this Tapo account has the plug's MAC address")
        self._base = f"https://{region_of(plugs[0])}-app-server.iot.i.tplinknbu.com/v1/things"
        self._id = str(plugs[0]["deviceId"])

    def _open_link(self, context: ssl.SSLContext) -> http.client.HTTPSConnection:
        """Reuse a recent connection, which is about four times faster than a new one.

        An older one may have died unnoticed, for example after a change of Wi-Fi.
        """
        host = urllib.parse.urlsplit(self._base).hostname
        fresh = time.monotonic() - self._link_used < LINK_SECONDS
        if self._link is None or self._link.host != host or not fresh:
            if self._link is not None:
                self._link.close()
            self._link = http.client.HTTPSConnection(host, timeout=REQUEST_SECONDS, context=context)
        return self._link

    def _call(self, path: str, body: dict | None = None, method: str = "GET") -> dict:
        for attempt in range(2):
            if not self._token:
                self._log_in()
            context = ssl.create_default_context(cafile=str(CA_FILE))
            try:
                answer = request(
                    self._base + path, context, body,
                    {"Authorization": f"ut|{self._token}",
                     "app-cid": f"app:TP-Link_Tapo_Android:{self._terminal}"}, method,
                    self._open_link(context))
                self._link_used = time.monotonic()
                problem = error_in(answer)
                if problem and problem[0] == TOKEN_EXPIRED:
                    raise CloudTokenExpired("the cloud token expired")
                if problem:
                    raise CloudError(f"cloud request failed: {problem[1]} (code {problem[0]})")
                return answer
            except CloudTokenExpired:
                self._token = None
                if attempt:
                    raise
        raise AssertionError("unreachable")

    # ---- plug ----
    def _shadow(self) -> tuple[bool, int]:
        """Return the last state the plug reported, and the version of that record."""
        if not self._token:
            self._log_in()  # sets the plug's id
        query = urllib.parse.urlencode({"thingNames": self._id})
        shadows = self._call(f"/shadows?{query}").get("shadows") or []
        reported = (shadows[0].get("state") or {}).get("reported") or {} if shadows else {}
        if not isinstance(reported.get("on"), bool) or not isinstance(shadows[0].get("version"), int):
            raise CloudError("the cloud did not report whether the plug is on")
        return reported["on"], shadows[0]["version"]

    def _check_online(self) -> None:
        """The cloud keeps the last state of a plug that has lost power or Wi-Fi."""
        try:
            things = self._call("?page=0").get("data") or []
        except CloudLoginError:
            raise
        except CloudError as exc:
            self._log.warning("could not check that the plug is online: %s", exc)
            return
        if any(t.get("thingName") == self._id and t.get("status") == 0 for t in things):
            raise CloudError("the plug is offline in the cloud")

    def state(self) -> bool:
        on, _ = self._shadow()
        now = time.monotonic()
        if self._online_checked is None or now - self._online_checked >= ONLINE_CHECK_SECONDS:
            self._check_online()
            self._online_checked = now
        return on

    def set_state(self, on: bool) -> None:
        """Switch the plug and wait until it reports the new state."""
        for attempt in range(3):
            _, version = self._shadow()  # a change must carry the next version number
            try:
                self._call(f"/{urllib.parse.quote(self._id, safe='')}/shadows",
                           {"version": version + 1, "state": {"desired": {"on": on}}}, "PATCH")
                break
            except CloudLoginError:
                raise
            except CloudError:
                if attempt == 2:
                    raise
                time.sleep(0.5)
        deadline = time.monotonic() + CONFIRM_SECONDS
        while self._shadow()[0] is not on:
            if time.monotonic() >= deadline:
                raise CloudError(f"the plug did not confirm that it is {'on' if on else 'off'}")
            time.sleep(0.5)
