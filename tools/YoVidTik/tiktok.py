from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
from threading import RLock
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from storage import read_json, write_json


API: str = "https://open.tiktokapis.com"
CALLBACK: str = "/auth/tiktok/callback/"
OAUTH_COOKIE: str = "yovidtik_tiktok"
SCOPES: dict[str, str] = {"draft": "video.upload", "direct": "video.publish"}
PRIVACY_LEVELS: set[str] = {"PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR", "SELF_ONLY"}
ACTIVE_STATUSES: set[str] = {"SENDING", "CHECK_REQUIRED", "PROCESSING_UPLOAD", "PROCESSING_DOWNLOAD", "SEND_TO_USER_INBOX"}
PROVIDER_STATUSES: set[str] = (ACTIVE_STATUSES - {"SENDING", "CHECK_REQUIRED"}) | {"PUBLISH_COMPLETE", "FAILED"}
CHUNK_BYTES: int = 16 * 1024 * 1024
MAX_VIDEO_BYTES: int = 4_000_000_000


class TikTokError(Exception):
    def __init__(self, message: str, status: int = 400, code: str = ""):
        super().__init__(message)
        self.status: int = status
        self.code: str = code


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER = build_opener(NoRedirect())


def exchange(request: Request, timeout: int = 20) -> tuple[int, bytes]:
    try:
        try:
            response = OPENER.open(request, timeout=timeout)
        except HTTPError as error:
            response = error
        with response:
            return response.getcode(), response.read(1_048_577)
    except (URLError, TimeoutError, OSError):
        raise TikTokError("Không kết nối được với TikTok. Hãy thử lại.", 502) from None


def api_error(code: object, status: int) -> TikTokError:
    messages: dict[str, str] = {
        "access_token_invalid": "Phiên TikTok đã hết hiệu lực. Hãy kết nối lại tài khoản.",
        "invalid_grant": "Ủy quyền TikTok đã hết hiệu lực. Hãy kết nối lại tài khoản.",
        "invalid_client": "TikTok không xác nhận Client key và Client secret. Kiểm tra thông tin của đúng môi trường.",
        "scope_not_authorized": "Tài khoản chưa cấp quyền TikTok cho thao tác này.",
        "rate_limit_exceeded": "TikTok đang giới hạn số lượt gọi. Hãy thử lại sau.",
        "spam_risk_too_many_posts": "Tài khoản đã đạt giới hạn đăng hiện tại của TikTok.",
        "spam_risk_too_many_pending_share": "Bạn có quá nhiều bản nháp đang chờ trong hộp thư TikTok.",
        "spam_risk_user_banned_from_posting": "TikTok hiện không cho tài khoản này đăng bài.",
        "unaudited_client_can_only_post_to_private_accounts": "Bản thử Direct Post cần tài khoản TikTok riêng tư và chế độ Chỉ mình tôi.",
        "privacy_level_option_mismatch": "Quyền riêng tư không còn khả dụng trên tài khoản TikTok này.",
    }
    provider_code: str = code if isinstance(code, str) and re.fullmatch(r"[a-zA-Z0-9_]{1,100}", code) else ""
    message: str = messages.get(provider_code, f"TikTok từ chối yêu cầu ({provider_code or status}).")
    return TikTokError(message, 429 if status == 429 else 502, provider_code)


def json_request(request: Request) -> dict:
    status, raw = exchange(request)
    if not raw and 200 <= status < 300:
        return {}
    try:
        data: dict = json.loads(raw) if len(raw) <= 1_048_576 else {}
    except (ValueError, UnicodeError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    error: object = data.get("error")
    code: object = error.get("code") if isinstance(error, dict) else error
    if not 200 <= status < 300 or code not in (None, "", "ok"):
        raise api_error(code, status)
    return data


def commercial_payload(payload: dict, creator: dict) -> dict:
    privacy: object = payload.get("privacy_level")
    if not isinstance(privacy, str) or privacy not in creator["privacy_levels"]:
        raise TikTokError("Hãy chọn ai có thể xem clip.")
    caption: object = payload.get("caption", "")
    if not isinstance(caption, str) or len(caption.encode("utf-16-le", "surrogatepass")) > 4400:
        raise TikTokError("Mô tả TikTok vượt quá 2.200 ký tự.")
    commercial: bool = payload.get("commercial") is True
    branded: bool = commercial and payload.get("branded") is True
    own_brand: bool = commercial and payload.get("own_brand") is True
    if commercial and not (branded or own_brand):
        raise TikTokError("Hãy chọn loại nội dung thương mại.")
    if branded and privacy not in {"PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS"}:
        raise TikTokError("Nội dung hợp tác có trả phí chỉ hỗ trợ Công khai hoặc Bạn bè.")
    return {
        "title": caption,
        "privacy_level": privacy,
        "disable_comment": creator["comment_disabled"] or payload.get("comments") is not True,
        "disable_duet": creator["duet_disabled"] or payload.get("duet") is not True,
        "disable_stitch": creator["stitch_disabled"] or payload.get("stitch") is not True,
        "brand_content_toggle": branded,
        "brand_organic_toggle": own_brand,
        "is_aigc": payload.get("aigc") is True,
    }


class TikTok:
    def __init__(self, storage: Path, port: int, duration: Callable[[Path], int]):
        self.client_key: str = os.getenv("YOVIDTIK_TIKTOK_CLIENT_KEY", "").strip()
        self.client_secret: str = os.getenv("YOVIDTIK_TIKTOK_CLIENT_SECRET", "").strip()
        self.scope_names: set[str] = {
            item.strip() for item in os.getenv("YOVIDTIK_TIKTOK_SCOPES", "video.upload,video.publish").split(",")
        } & set(SCOPES.values())
        self.public_posts: bool = os.getenv("YOVIDTIK_TIKTOK_PUBLIC_POSTS") == "1"
        self.host: str = f"127.0.0.1:{port}"
        self.redirect_uri: str = f"http://{self.host}{CALLBACK}"
        self.duration = duration
        self.lock = RLock()
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="yovidtik-tiktok")
        self.sending: bool = False
        self.session: dict | None = None
        self.oauth: dict[str, tuple[str, str, float]] = {}
        self.tickets: dict[str, tuple[str, int, str, str, float]] = {}
        self.post_path: Path = storage / "tiktok-posts.json"
        self.posts: dict = read_json(self.post_path) or {}
        self.checked: dict[str, float] = {}
        for record in self.posts.values():
            if isinstance(record, dict) and record.get("status") == "SENDING":
                record["status"] = "CHECK_REQUIRED" if record.get("publish_id") else "FAILED"
                record["message"] = "YoVidTik đã dừng trong lúc gửi clip."

    def account(self) -> dict:
        with self.lock:
            session: dict = self.session or {}
            if session.get("refresh_until", 0) <= time.time():
                session = {}
            return {
                "configured": bool(self.client_key and self.client_secret and self.scope_names),
                "connected": bool(session),
                "name": session.get("name", ""),
                "scopes": sorted(session.get("scopes", ())),
                "public_posts": self.public_posts,
                "sending": self.sending,
            }

    def begin(self, host: str) -> tuple[str, str]:
        if not self.account()["configured"]:
            raise TikTokError("Hãy cấu hình Client key, Client secret và quyền TikTok trước.")
        if host != self.host:
            raise TikTokError(f"Hãy mở YoVidTik tại http://{self.host}/ để kết nối TikTok.")
        with self.lock:
            if self.sending:
                raise TikTokError("Hãy đợi clip gửi xong trước khi kết nối tài khoản khác.", 409)
            now: float = time.monotonic()
            self.oauth = {key: value for key, value in self.oauth.items() if value[2] > now}
            state: str = secrets.token_urlsafe(32)
            nonce: str = secrets.token_urlsafe(32)
            verifier: str = secrets.token_urlsafe(48)
            self.oauth[state] = (nonce, verifier, now + 600)
        query: str = urlencode({
            "client_key": self.client_key, "response_type": "code", "redirect_uri": self.redirect_uri,
            "scope": ",".join(sorted(self.scope_names | {"user.info.basic"})), "state": state,
            "code_challenge": hashlib.sha256(verifier.encode("ascii")).hexdigest(), "code_challenge_method": "S256",
        })
        return f"https://www.tiktok.com/v2/auth/authorize/?{query}", nonce

    def complete(self, state: str, nonce: str, code: str, denied: bool) -> None:
        with self.lock:
            pending: tuple[str, str, float] | None = self.oauth.get(state)
            if not pending or pending[2] <= time.monotonic() or not nonce.isascii() or not secrets.compare_digest(pending[0], nonce):
                raise TikTokError("Phiên kết nối đã hết hạn hoặc không hợp lệ. Hãy thử lại.")
            del self.oauth[state]
            if denied or not code:
                raise TikTokError("TikTok chưa cấp quyền cho YoVidTik.")
            if self.sending:
                raise TikTokError("Hãy đợi clip gửi xong trước khi đổi tài khoản.", 409)
            result: dict = self.oauth_request("/v2/oauth/token/", {
                "grant_type": "authorization_code", "code": code, "redirect_uri": self.redirect_uri, "code_verifier": pending[1],
            })
            session: dict = self.parse_tokens(result)
            if "user.info.basic" not in session["scopes"]:
                raise TikTokError("Hãy cấp quyền xem tên tài khoản TikTok để xác nhận danh tính.")
            response: dict = self.request("/v2/user/info/?fields=open_id,display_name", session["access_token"])
            user: dict = response.get("user", {})
            if not isinstance(user, dict) or user.get("open_id") != session["open_id"] or not user.get("display_name"):
                raise TikTokError("TikTok không trả thông tin tài khoản hợp lệ.", 502)
            session["name"] = str(user["display_name"])
            self.session = session
            self.tickets.clear()

    def disconnect(self) -> None:
        with self.lock:
            if self.sending:
                raise TikTokError("Hãy đợi quá trình gửi clip hoàn tất trước khi ngắt kết nối.", 409)
            session: dict | None = self.session
            if session:
                try:
                    token: str = self.access_token()
                    self.oauth_request("/v2/oauth/revoke/", {"token": token})
                except TikTokError as error:
                    if error.code not in {"access_token_invalid", "invalid_grant"} and error.status != 401:
                        raise
            self.session = None
            self.tickets.clear()
            self.oauth.clear()

    def oauth_request(self, endpoint: str, values: dict) -> dict:
        data: bytes = urlencode({**values, "client_key": self.client_key, "client_secret": self.client_secret}).encode("ascii")
        return json_request(Request(API + endpoint, data, {"Content-Type": "application/x-www-form-urlencoded"}))

    def parse_tokens(self, data: dict) -> dict:
        now: float = time.time()
        try:
            if any(not isinstance(data.get(key), str) or not data[key] for key in ("access_token", "refresh_token", "open_id", "scope")):
                raise ValueError
            return {
                "access_token": data["access_token"], "refresh_token": data["refresh_token"], "open_id": data["open_id"],
                "scopes": {scope.strip() for scope in data["scope"].split(",")},
                "access_until": now + int(data["expires_in"]), "refresh_until": now + int(data["refresh_expires_in"]),
            }
        except (KeyError, TypeError, ValueError):
            raise TikTokError("TikTok không trả phiên kết nối hợp lệ.", 502) from None

    def access_token(self, scope: str = "") -> str:
        with self.lock:
            session: dict | None = self.session
            if not session or session["refresh_until"] <= time.time():
                raise TikTokError("Hãy kết nối lại tài khoản TikTok.", 401)
            if scope and scope not in session["scopes"]:
                raise TikTokError(f"Tài khoản chưa cấp quyền {scope}.", 403)
            if session["access_until"] <= time.time() + 30:
                try:
                    response: dict = self.oauth_request("/v2/oauth/token/", {"grant_type": "refresh_token", "refresh_token": session["refresh_token"]})
                    refreshed: dict = self.parse_tokens(response)
                except TikTokError as error:
                    if error.code in {"invalid_grant", "access_token_invalid"}:
                        self.session = None
                    raise
                if refreshed["open_id"] != session["open_id"]:
                    self.session = None
                    raise TikTokError("Tài khoản TikTok đã thay đổi. Hãy kết nối lại.", 401)
                session.update(refreshed)
                if scope and scope not in session["scopes"]:
                    raise TikTokError(f"Tài khoản chưa cấp quyền {scope}.", 403)
            return session["access_token"]

    def request(self, endpoint: str, access_token: str, values: dict | None = None) -> dict:
        body: bytes | None = json.dumps(values).encode("utf-8") if values is not None else None
        headers: dict[str, str] = {"Authorization": f"Bearer {access_token}", "Content-Type": "application/json; charset=UTF-8"}
        response: dict = json_request(Request(API + endpoint, body, headers))
        data: object = response.get("data")
        if not isinstance(data, dict):
            raise TikTokError("TikTok không trả dữ liệu hợp lệ.", 502)
        return data

    def creator(self, token: str, duration: int) -> dict:
        data: dict = self.request("/v2/post/publish/creator_info/query/", token, {})
        name: object = data.get("creator_nickname") or data.get("creator_username")
        maximum: object = data.get("max_video_post_duration_sec")
        options: object = data.get("privacy_level_options")
        if not isinstance(name, str) or type(maximum) is not int or not isinstance(options, list):
            raise TikTokError("TikTok không trả tùy chọn đăng hợp lệ.", 502)
        privacy: list[str] = [item for item in options if isinstance(item, str) and item in PRIVACY_LEVELS]
        if not self.public_posts:
            privacy = [item for item in privacy if item == "SELF_ONLY"]
        if not privacy:
            raise TikTokError("Tài khoản chưa có quyền riêng tư phù hợp để đăng trong chế độ này.")
        if duration > maximum * 1000:
            raise TikTokError(f"Clip dài hơn giới hạn {maximum} giây của tài khoản TikTok này.")
        return {
            "name": name, "username": data.get("creator_username", ""), "privacy_levels": privacy,
            "comment_disabled": data.get("comment_disabled") is not False,
            "duet_disabled": data.get("duet_disabled") is not False,
            "stitch_disabled": data.get("stitch_disabled") is not False,
        }

    def post_key(self, job_id: str, part: int, mode: str, account: str) -> str:
        return hashlib.sha256(f"{self.client_key}:{account}:{job_id}:{part}:{mode}".encode("utf-8")).hexdigest()

    def prepare(self, job_id: str, part: int, mode: str, clip: Path) -> dict:
        with self.lock:
            token: str = self.access_token(SCOPES[mode])
            account: dict = self.session
            key: str = self.post_key(job_id, part, mode, account["open_id"])
            previous: dict = self.posts.get(key, {}).copy()
        if previous and previous["status"] != "FAILED":
            return {"post": previous}
        duration: int = self.duration(clip)
        if not 0 < duration <= 600_000:
            raise TikTokError("TikTok hỗ trợ clip dài tối đa 10 phút.")
        creator: dict = self.creator(token, duration) if mode == "direct" else {"name": account["name"]}
        with self.lock:
            if self.session is not account:
                raise TikTokError("Tài khoản đã thay đổi. Hãy mở lại hộp thoại gửi clip.", 409)
            now: float = time.monotonic()
            self.tickets = {key: value for key, value in self.tickets.items() if value[4] > now}
            ticket: str = secrets.token_urlsafe(32)
            self.tickets[ticket] = (job_id, part, mode, account["open_id"], now + 600)
        return {"ticket": ticket, "creator": creator, "post": previous}

    def queue(self, job_id: str, part: int, mode: str, clip: Path, payload: dict) -> dict:
        if payload.get("consent") is not True:
            raise TikTokError("Hãy xác nhận trước khi gửi clip sang TikTok.")
        ticket: object = payload.get("ticket")
        with self.lock:
            account: dict = self.session or {}
            if account.get("refresh_until", 0) <= time.time():
                raise TikTokError("Hãy kết nối lại tài khoản TikTok.", 401)
            if SCOPES[mode] not in account.get("scopes", ()):
                raise TikTokError(f"Hãy kết nối tài khoản có quyền {SCOPES[mode]}.", 403)
            key: str = self.post_key(job_id, part, mode, account["open_id"])
            previous: dict = self.posts.get(key, {})
            if previous and previous["status"] != "FAILED":
                return previous.copy()
            if self.sending:
                raise TikTokError("Đang gửi clip khác sang TikTok. Hãy thử lại khi gửi xong.", 409)
            intent: tuple | None = self.tickets.get(ticket) if isinstance(ticket, str) else None
            if not intent or intent[:4] != (job_id, part, mode, account["open_id"]) or intent[4] <= time.monotonic():
                raise TikTokError("Phiên xác nhận đã hết hạn. Hãy mở lại hộp thoại gửi clip.", 409)
            try:
                size: int = clip.stat().st_size
            except FileNotFoundError:
                raise TikTokError("Clip đã xuất không còn trên máy.", 404) from None
            if not 0 < size <= MAX_VIDEO_BYTES:
                raise TikTokError("TikTok hỗ trợ tệp video có dung lượng tối đa 4 GB.")
            record: dict = {"status": "SENDING", "size": size, "uploaded_bytes": 0}
            self.posts[key] = record
            try:
                self.save()
            except OSError:
                if previous:
                    self.posts[key] = previous
                else:
                    del self.posts[key]
                raise TikTokError("Không lưu được trạng thái TikTok trên máy.", 500) from None
            self.checked.pop(key, None)
            del self.tickets[ticket]
            self.sending = True
            self.worker.submit(self.send, key, mode, clip, size, payload)
            return record.copy()

    def save(self) -> None:
        write_json(self.post_path, self.posts)

    def update(self, key: str, **changes: object) -> None:
        with self.lock:
            self.posts[key].update(changes)
            self.save()

    def send(self, key: str, mode: str, clip: Path, size: int, payload: dict) -> None:
        publish_id: str = ""
        try:
            token: str = self.access_token(SCOPES[mode])
            chunk_size: int = size if size < 2 * CHUNK_BYTES else CHUNK_BYTES
            chunks: int = size // chunk_size
            values: dict = {"source_info": {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": chunk_size, "total_chunk_count": chunks}}
            endpoint: str = "/v2/post/publish/inbox/video/init/"
            if mode == "direct":
                creator: dict = self.creator(token, self.duration(clip))
                values["post_info"] = commercial_payload(payload, creator)
                self.update(key, username=creator["username"])
                endpoint = "/v2/post/publish/video/init/"
            with clip.open("rb") as video:
                if os.fstat(video.fileno()).st_size != size:
                    raise TikTokError("Tệp MP4 đã thay đổi. Hãy mở lại clip rồi thử lại.")
                data: dict = self.request(endpoint, token, values)
                upload_url: object = data.get("upload_url")
                raw_id: object = data.get("publish_id")
                if not isinstance(raw_id, str) or not raw_id:
                    raise TikTokError("TikTok không trả mã theo dõi cho clip.", 502)
                publish_id = raw_id
                self.update(key, publish_id=publish_id)
                if not isinstance(upload_url, str):
                    raise TikTokError("TikTok không trả địa chỉ nhận video.", 502)
                address = urlsplit(upload_url)
                if address.scheme != "https" or not address.hostname or not address.hostname.endswith(".tiktokapis.com") or address.username or address.password:
                    raise TikTokError("TikTok trả địa chỉ nhận video không hợp lệ.", 502)
                start: int = 0
                for index in range(chunks):
                    end: int = size if index == chunks - 1 else start + chunk_size
                    contents: bytes = video.read(end - start)
                    if len(contents) != end - start:
                        raise TikTokError("Tệp MP4 đã thay đổi trong khi gửi.")
                    headers: dict[str, str] = {"Content-Type": "video/mp4", "Content-Range": f"bytes {start}-{end - 1}/{size}"}
                    status, _ = exchange(Request(upload_url, contents, headers, method="PUT"), timeout=90)
                    if status != (201 if end == size else 206):
                        raise TikTokError(f"TikTok từ chối nhận dữ liệu clip (HTTP {status}).", 502)
                    start = end
                    with self.lock:
                        self.posts[key]["uploaded_bytes"] = end
            self.update(key, status="PROCESSING_UPLOAD", message="")
        except Exception as error:
            message: str = str(error) if isinstance(error, TikTokError) else "Không thể gửi hoặc lưu trạng thái clip trên máy."
            try:
                self.update(key, status="CHECK_REQUIRED" if publish_id else "FAILED", message=message)
            except OSError:
                pass
        finally:
            with self.lock:
                self.sending = False

    def status(self, job_id: str, part: int, mode: str) -> dict:
        with self.lock:
            account: dict = self.session or {}
            if not account:
                raise TikTokError("Hãy kết nối lại tài khoản TikTok để xem kết quả.", 401)
            key: str = self.post_key(job_id, part, mode, account["open_id"])
            record: dict = self.posts.get(key, {})
            publish_id: str = record.get("publish_id", "")
            now: float = time.monotonic()
            if not publish_id or record["status"] not in ACTIVE_STATUSES - {"SENDING"} or now - self.checked.get(key, -10) < 5:
                return record.copy()
            token: str = self.access_token(SCOPES[mode])
            self.checked[key] = now
        data: dict = self.request("/v2/post/publish/status/fetch/", token, {"publish_id": publish_id})
        status: object = data.get("status")
        if not isinstance(status, str) or status not in PROVIDER_STATUSES:
            raise TikTokError("TikTok chưa trả trạng thái clip hợp lệ. Hãy thử lại.", 502)
        with self.lock:
            if self.session is not account or self.posts.get(key) is not record:
                raise TikTokError("Tài khoản đã thay đổi. Hãy mở lại kết quả.", 409)
            if record["status"] == "CHECK_REQUIRED" and status == "PROCESSING_UPLOAD":
                return record.copy()
            message: str = ""
            reason: object = data.get("fail_reason")
            if status == "FAILED" and isinstance(reason, str) and re.fullmatch(r"[a-zA-Z0-9_]{1,100}", reason):
                message = f"TikTok báo lỗi: {reason}."
            changes: dict = {"status": status, "message": message}
            post_ids: object = data.get("publicaly_available_post_id") or data.get("publicly_available_post_id")
            username: object = record.get("username")
            if isinstance(post_ids, list) and post_ids and isinstance(username, str) and re.fullmatch(r"[a-zA-Z0-9_.]+", username):
                video_id: str = str(post_ids[0])
                if re.fullmatch(r"[0-9]{1,24}", video_id):
                    changes["post_url"] = f"https://www.tiktok.com/@{username}/video/{video_id}"
            if any(record.get(name) != value for name, value in changes.items()):
                try:
                    self.update(key, **changes)
                except OSError:
                    raise TikTokError("Không lưu được trạng thái TikTok trên máy.", 500) from None
            return record.copy()
