# Tự gia hạn app khi cắm cáp

Cắm iPhone/iPad vào máy Linux bằng cáp USB, ipaload tự gia hạn các app sắp hết hạn rồi hiện
thông báo kết quả trên màn hình.

> **Trạng thái:** đã test với Apple và thiết bị giả lập. Chưa chạy với iPhone/iPad thật.

## Bật (làm một lần)

```bash
sudo apt install libnotify-bin dunst   # để có thông báo; dunst là chương trình hiện thông báo hay dùng với i3
ipaload auto enable                    # hoặc: ipaload auto enable --days 2
```

Lệnh bật một dịch vụ chạy nền của riêng bạn (không cần root) và gửi một thông báo thử.

Sau đó **cài lại mỗi app một lần** bằng đúng lệnh đã dùng trước đây, vì bản cũ hơn 0.4.0 không giữ IPA:

```bash
ipaload install MyApp.ipa                            # lệnh thường
ipaload install App.ipa --bundle-id com.cu.TEAMID    # nếu lần đầu có dùng --bundle-id
ipaload install App.ipa --apple-id khac@icloud.com   # nếu lần đầu dùng Apple ID khác
```

Đừng xoá app trên máy trước khi cài lại, để giữ dữ liệu. `ipaload apps` cho xem danh sách đã ghi nhớ.

## Mỗi lần cắm cáp

- App còn dưới 3 ngày được ký lại từ bản sao IPA và cài đè, với đúng bundle id, Apple ID, team và
  tuỳ chọn của lần cài gần nhất. App còn hạn dài được bỏ qua.
- App bạn đã xoá khỏi máy sẽ không bị cài lại.
- Máy đang khoá, chưa bấm Tin cậy hoặc mất mạng: thử lại trong khoảng 2 phút rồi mới báo lỗi.
- Cắm liên tục nhiều ngày: kiểm tra lại mỗi 6 giờ.

## Gia hạn qua Wi-Fi, không cần cắm cáp

Bật một lần cho **từng** máy, khi đang cắm cáp và mở khoá:

```bash
ipaload wifi on        # đang cắm nhiều máy: thêm --udid UDID
```

Rút cáp, để máy mở khoá và cùng mạng với máy tính, rồi kiểm tra: `ipaload wifi status`.

Khi `ipaload auto` đang bật và có app còn dưới 3 ngày:

- ipaload tìm máy qua Wi-Fi, cách nhau 10 đến 30 phút, tới khi gia hạn được. Máy đang ngủ thường
  không trả lời, nên lúc bạn đang dùng máy là dễ thành công nhất.
- App đang mở có thể bị đóng khi được cài lại. Dữ liệu vẫn giữ.
- Còn dưới 1 ngày mà vẫn chưa kết nối được thì có thông báo nhắc bạn mở khoá máy hoặc cắm cáp.
- Máy Linux phải đang bật và bạn đã đăng nhập vào nó.

`ipaload install`, `ipaload renew` và `ipaload livecontainer` cũng tự dùng Wi-Fi khi không có máy cắm cáp.
Nếu có tường lửa, hãy cho phép mDNS (UDP 5353). Tắt: `ipaload wifi off`.

> Kết nối Wi-Fi đã thấy được iPhone thật chạy iOS 27.2.1. Bước cài app qua Wi-Fi chưa chạy thử trên máy thật.

## Gia hạn qua Tailscale, khi iPhone/iPad ở Wi-Fi khác

Cần Tailscale bật trên cả máy Linux và iPhone/iPad, cùng một tailnet. Ở nhà, cắm cáp hoặc cùng Wi-Fi, mở khoá máy:

```bash
ipaload tailscale on
```

Lệnh ghép đôi (không hỏi gì trên máy), tìm địa chỉ Tailscale rồi kết nối thử. Sau đó `ipaload auto` thử lần lượt
Wi-Fi rồi Tailscale khi có app sắp hết hạn.

- iPhone/iPad phải mở khoá và đang kết nối **một Wi-Fi bất kỳ**. Chỉ dùng 4G/5G thì iOS không trả lời.
- Thử đường Tailscale ngay ở nhà: `ipaload renew --all --tailscale`.
- Sau khi iPhone khởi động lại, cổng kết nối có thể đổi. ipaload tự dò cổng mới, kể cả khi tự gia hạn
  (mất tối đa khoảng 2 phút). Mở khoá iPhone ít nhất một lần sau khi khởi động lại.
- Tắt: `ipaload tailscale off`.

> Đã gia hạn thật qua Tailscale trên iPhone (iOS 27.2.1). Phần tự dò cổng mới chỉ thử với thiết bị giả lập.

## Khi Apple đòi đăng nhập lại

Mật khẩu không được lưu, nên lúc này máy không tự làm tiếp được. Thông báo đỏ "Apple đòi đăng nhập lại"
sẽ hiện ra. Để cáp cắm, mở terminal và chạy lệnh sau, rồi nhập mật khẩu và mã 2FA:

```bash
ipaload renew
```

## Các lệnh

| Lệnh | Ý nghĩa |
|---|---|
| `ipaload auto status` | đang bật hay tắt, kết quả lần gần nhất, danh sách app |
| `ipaload auto disable` | tắt |
| `ipaload wifi on` / `off` / `status` | gia hạn qua Wi-Fi cho từng máy |
| `ipaload tailscale on` / `off` / `status` | gia hạn qua Tailscale cho từng máy |
| `ipaload renew` | gia hạn ngay app còn dưới 3 ngày (`--all`: mọi app) |
| `ipaload apps forget BUNDLE_ID` | thôi gia hạn một app và xoá bản sao IPA (app trên máy còn nguyên) |
| `journalctl --user -u ipaload-auto` | log chi tiết |

Bản sao IPA nằm ở `~/.local/share/ipaload/ipa`. Mỗi app chỉ giữ bản cài gần nhất.
