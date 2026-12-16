# YoVidTik

YoVidTik cắt video, tách và ghép âm thanh từ YouTube hoặc tệp trên máy Windows. Xem [hướng dẫn cài đặt và sử dụng](docs/guide.html).

## Cấu trúc dự án

- `app.py` phục vụ giao diện và API trên máy. `storage.py` quản lý dữ liệu cục bộ, còn `progress.py` chạy và theo dõi các công cụ xử lý video.
- `index.html` là giao diện cắt video. `web/app.css` và `web/app.js` chứa kiểu hiển thị và hành vi của giao diện.
- `tiktok.py` xử lý Login Kit và Content Posting API. `web/tiktok.js` quản lý giao diện kết nối, gửi clip và hiển thị kết quả.
- `docs/` là website tài liệu tĩnh. Sau khi chạy `start.cmd`, có thể xem tại `http://127.0.0.1:8765/docs/` với cổng mặc định.

## Đường dẫn dùng trong TikTok Developer Portal

Chỉ triển khai nội dung thư mục `docs/` lên hosting tĩnh. Nếu dùng GitHub Pages, chọn `/docs` làm thư mục nguồn. Trang chủ phải hiển thị thông tin YoVidTik cùng liên kết đến điều khoản và quyền riêng tư. [Cấu hình nguồn GitHub Pages](https://docs.github.com/en/pages/getting-started-with-github-pages/configuring-a-publishing-source-for-your-github-pages-site)

| Ô trong Developer Portal | Đường dẫn sau khi triển khai |
| --- | --- |
| Web/Desktop URL | URL gốc của website tài liệu |
| Terms of Service URL | `terms.html` dưới URL gốc |
| Privacy Policy URL | `privacy.html` dưới URL gốc |

Xác minh quyền sở hữu các URL trong **URL properties** trước khi gửi hồ sơ Production. [Hướng dẫn xác minh URL](https://developers.tiktok.com/docs/en/getting-started-create-an-app#verify-url-ownership)

## Chạy thử tích hợp TikTok Sandbox

1. Trong TikTok Developer Portal, tạo Sandbox và thêm tài khoản thử nghiệm vào **Target users**. Thêm **Login Kit** và **Content Posting API**, bật **Direct Post** nếu thử luồng đăng trực tiếp.
2. Trong **Login Kit → Desktop**, đăng ký chính xác URI `http://127.0.0.1:8765/auth/tiktok/callback/`. Nếu chạy với cổng khác, đăng ký URI tương ứng. Đăng ký cùng quyền `user.info.basic`, `video.upload` và `video.publish` cho hai luồng.
3. Chạy các lệnh dưới đây trong PowerShell ở thư mục ứng dụng, dùng thông tin của **Sandbox**. Giá trị bí mật chỉ được đọc vào môi trường của tiến trình chạy app.

```powershell
$env:YOVIDTIK_TIKTOK_CLIENT_KEY = Read-Host 'TikTok Sandbox Client key'
$tiktokClientSecret = Read-Host 'TikTok Sandbox Client secret' -AsSecureString
$env:YOVIDTIK_TIKTOK_CLIENT_SECRET = [System.Net.NetworkCredential]::new('', $tiktokClientSecret).Password
.\start.cmd
```

4. Trong tab YoVidTik vừa mở, bấm **Login**, cắt video rồi chọn **Đăng lên TikTok** trên clip đã xuất. **Gửi bản nháp** chuyển clip vào luồng chỉnh sửa của TikTok qua thông báo Hộp thư. **Đăng trực tiếp** mở hộp thoại để xem lại clip, chọn quyền riêng tư và xác nhận.
5. Sau khi gửi, mở lại nút của clip để xem kết quả. YoVidTik giữ token trong bộ nhớ của tiến trình và lưu trạng thái gửi trong `.yovidtik/tiktok-posts.json`. Sau khi khởi động lại, kết nối lại cùng tài khoản để tiếp tục kiểm tra các lần gửi trước.

Mặc định, Direct Post chỉ cho chọn **Chỉ mình tôi** và TikTok có thể yêu cầu tài khoản thử được đặt ở chế độ riêng tư. Chỉ đặt `YOVIDTIK_TIKTOK_PUBLIC_POSTS=1` khi TikTok đã hoàn tất audit cho ứng dụng Production. Để thử một luồng, đặt `YOVIDTIK_TIKTOK_SCOPES` thành `video.upload` hoặc `video.publish` trước khi khởi động. [Sandbox](https://developers.tiktok.com/docs/en/add-a-sandbox) · [Login Kit Desktop](https://developers.tiktok.com/docs/en/login-kit-desktop) · [Direct Post](https://developers.tiktok.com/docs/en/content-posting-api-get-started)
