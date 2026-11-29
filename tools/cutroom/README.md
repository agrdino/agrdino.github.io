# Cutroom

Cutroom chia video YouTube thành các clip MP4 trên máy Windows. Xem [hướng dẫn cài đặt và sử dụng](docs/guide.html).

## Cấu trúc dự án

- `app.py` phục vụ giao diện và API trên máy. `storage.py` quản lý dữ liệu cục bộ, còn `progress.py` chạy và theo dõi các công cụ xử lý video.
- `index.html` là giao diện cắt video. `web/app.css` và `web/app.js` chứa kiểu hiển thị và hành vi của giao diện.
- `docs/` là website tài liệu tĩnh. Sau khi chạy `start.cmd`, có thể xem tại `http://127.0.0.1:8765/docs/` với cổng mặc định.

## Đường dẫn dùng trong TikTok Developer Portal

Chỉ triển khai nội dung thư mục `docs/` lên hosting tĩnh. Nếu dùng GitHub Pages, chọn `/docs` làm thư mục nguồn. Trang chủ phải hiển thị thông tin Cutroom cùng liên kết đến điều khoản và quyền riêng tư. [Cấu hình nguồn GitHub Pages](https://docs.github.com/en/pages/getting-started-with-github-pages/configuring-a-publishing-source-for-your-github-pages-site)

| Ô trong Developer Portal | Đường dẫn sau khi triển khai |
| --- | --- |
| Web/Desktop URL | URL gốc của website tài liệu |
| Terms of Service URL | `terms.html` dưới URL gốc |
| Privacy Policy URL | `privacy.html` dưới URL gốc |

Xác minh quyền sở hữu các URL trong **URL properties** trước khi gửi hồ sơ Production. Bản tài liệu này mô tả Cutroom hiện tại. Khi triển khai đăng nhập hoặc gửi clip lên TikTok, cập nhật các trang liên quan theo cách tích hợp thực tế, bao gồm dữ liệu tài khoản, token, nội dung được gửi và cách ngắt kết nối. [Hướng dẫn xác minh URL](https://developers.tiktok.com/docs/en/getting-started-create-an-app#verify-url-ownership)
