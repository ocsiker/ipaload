# Hướng dẫn cài đặt và sử dụng ipaload

Tài liệu này đi từng bước, từ máy Linux mới tinh tới lúc app chạy trên iPhone.
Nếu chỉ cần bản tóm tắt, xem [README](../README.md).

## 1. Cần chuẩn bị gì

- Máy Linux: Ubuntu/Debian, Fedora hoặc Arch. Python 3.10 trở lên (`python3 --version`).
- iPhone và **cáp truyền dữ liệu** (nhiều cáp rẻ chỉ sạc được).
- Một Apple ID (miễn phí là đủ). Nên dùng Apple ID phụ.
- File `.ipa` **đã giải mã** (IPA tải thẳng từ App Store sẽ bị từ chối).

## 2. Cài đặt tự động (khuyên dùng)

```bash
git clone https://github.com/ocsiker/ipaload.git
cd ipaload
./install.sh
```

Script sẽ:

1. cài `usbmuxd` (dịch vụ nói chuyện với iPhone qua USB) và công cụ build;
2. tải và build `zsign` (công cụ ký IPA), chép vào `/usr/local/bin`;
3. tạo môi trường Python riêng ở `~/.venvs/ipaload` và cài ipaload vào đó;
4. tạo lệnh `ipaload` ở `~/.local/bin`.

Script sẽ hỏi mật khẩu `sudo` cho bước 1 và 2. Đừng chạy cả script bằng `sudo`.
Nếu cuối cùng có cảnh báo `~/.local/bin chưa có trong PATH`, chạy:

```bash
echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.bashrc && source ~/.bashrc
```

Kiểm tra:

```bash
ipaload --version
ipaload doctor      # kiểm tra zsign, usbmuxd và các máy chủ anisette
```

## 3. Cài đặt thủ công (nếu script không chạy được)

```bash
# 3.1 usbmuxd + công cụ build (Ubuntu/Debian)
sudo apt install -y usbmuxd python3-venv git g++ make pkg-config libssl-dev zlib1g-dev
sudo systemctl enable --now usbmuxd

# 3.2 zsign
git clone --depth 1 https://github.com/zhlynn/zsign.git /tmp/zsign
make -C /tmp/zsign/build/linux
sudo install -m755 /tmp/zsign/bin/zsign /usr/local/bin/zsign

# 3.3 ipaload (đứng trong thư mục mã nguồn, nơi có pyproject.toml)
python3 -m venv ~/.venvs/ipaload
~/.venvs/ipaload/bin/pip install .
mkdir -p ~/.local/bin && ln -sf ~/.venvs/ipaload/bin/ipaload ~/.local/bin/ipaload
```

Lưu ý: **không** dùng `pip install --break-system-packages`. Cách đó cài vào Python
của hệ thống và có thể làm hỏng các gói khác. Luôn cài vào venv như trên.

Fedora: `sudo dnf install usbmuxd python3 git gcc-c++ make openssl-devel zlib-devel`.
Arch: `sudo pacman -S usbmuxd python git gcc make openssl zlib`.

## 4. Chuẩn bị iPhone (làm một lần)

1. Cắm cáp, mở khoá iPhone, bấm **Tin cậy máy tính này**.
2. Chạy `ipaload devices`. Phải thấy tên và UDID của máy.
3. iOS 16 trở lên: bật **Chế độ nhà phát triển** ở Cài đặt → Quyền riêng tư & Bảo mật.
   Nếu chưa thấy mục này, cài thử một app bằng ipaload trước, mục sẽ hiện ra.
   Bật xong máy sẽ khởi động lại.

Không thấy iPhone? Thử theo thứ tự:

```bash
lsusb | grep -i apple                 # không có dòng nào: đổi cáp hoặc cổng USB
systemctl status usbmuxd --no-pager   # không chạy: sudo systemctl restart usbmuxd
```

Sau đó rút cáp, cắm lại và mở khoá máy.

## 5. Đăng nhập Apple ID (làm một lần)

```bash
ipaload login --apple-id ban@icloud.com
```

- Gõ mật khẩu khi được hỏi. Mật khẩu **không** bao giờ được lưu.
- Khi được hỏi mã 6 số:
  - nhập mã hiện trên iPhone, iPad hoặc Mac của bạn;
  - nếu không thấy thông báo, tự lấy mã trên iPhone: **Cài đặt → [tên bạn] →
    Đăng nhập & Bảo mật → Xác thực hai yếu tố → Nhận mã xác minh**;
  - hoặc gõ `gui` để Apple gửi lại, `sms` để nhận mã qua tin nhắn.
- Thấy `Đăng nhập thành công` là xong. Phiên đăng nhập được lưu ở
  `~/.config/ipaload/` (chỉ tài khoản của bạn đọc được).

## 6. Cài app

```bash
ipaload info  ~/Downloads/MyApp.ipa      # xem thông tin, có bị mã hoá không
ipaload install ~/Downloads/MyApp.ipa
```

Lần đầu cài, mở app sẽ báo "Nhà phát triển không được tin cậy". Vào
**Cài đặt → Cài đặt chung → VPN & Quản lý thiết bị** → chọn Apple ID của bạn → **Tin cậy**.

Tuỳ chọn hay dùng:

| Lệnh | Ý nghĩa |
|---|---|
| `--udid 0000…` | chọn máy khi cắm nhiều iPhone |
| `--bundle-id com.ten.app` | đặt bundle id riêng (tái dùng App ID cũ) |
| `--keep-extensions` | giữ extension (thường lỗi với Apple ID miễn phí) |
| `-o signed.ipa` | giữ lại IPA đã ký |
| `ipaload sign app.ipa -o out.ipa` | chỉ ký, không cài |

## 7. Gia hạn mỗi 7 ngày

App ký bằng Apple ID miễn phí hết hạn sau 7 ngày. Bật tự gia hạn một lần, sau đó chỉ cần cắm cáp:

```bash
ipaload auto enable
```

Chi tiết ở [TU-GIA-HAN.md](TU-GIA-HAN.md). Muốn gia hạn tay: `ipaload renew`, hoặc chạy lại đúng lệnh
`ipaload install` cũ (kèm `--bundle-id`, `--apple-id` nếu lần đầu có dùng).

App ID và chứng chỉ được tái dùng, không tốn thêm lượt. Dữ liệu trong app vẫn giữ nguyên.
Nếu phiên đăng nhập đã hết hạn, ipaload sẽ hỏi lại mật khẩu và mã 2FA.

Giới hạn của Apple ID miễn phí: tối đa 3 app cùng lúc trên một máy, 10 App ID mới mỗi 7 ngày,
2 chứng chỉ phát triển.

## 8. Cập nhật và gỡ cài đặt

```bash
cd ~/ipaload && git pull && ./install.sh    # cập nhật
./install.sh --uninstall                      # gỡ ipaload
rm -rf ~/.config/ipaload ~/.local/share/ipaload   # xoá luôn phiên đăng nhập, khoá và IPA đã giữ
```

## 9. Đóng gói bản phát hành

Tạo file cài đặt Python (wheel), để lần sau không cần mã nguồn:

```bash
~/.venvs/ipaload/bin/pip install build
~/.venvs/ipaload/bin/python -m build      # tạo dist/ipaload-0.6.1-py3-none-any.whl và .tar.gz
```

Đưa lên GitHub Releases:

```bash
git tag v0.6.1 && git push origin v0.6.1
gh release create v0.6.1 dist/* --title "ipaload 0.6.1" --notes "Ghi chú phát hành"
```

(hoặc trên web: tab Releases → Draft a new release → kéo thả các file trong `dist/`).

Cài từ bản phát hành trên một máy khác (vẫn cần usbmuxd và zsign như mục 3.1, 3.2):

```bash
python3 -m venv ~/.venvs/ipaload
~/.venvs/ipaload/bin/pip install https://github.com/ocsiker/ipaload/releases/download/v0.6.1/ipaload-0.6.1-py3-none-any.whl
# hoặc thẳng từ repo:
~/.venvs/ipaload/bin/pip install git+https://github.com/ocsiker/ipaload.git
```

Khi ra bản mới: sửa `version` trong `pyproject.toml` và `ipaload/__init__.py`, commit,
rồi lặp lại các bước tag, build và release ở trên.

## 10. Khi có lỗi

Chạy lại với chế độ gỡ lỗi để xem chi tiết:

```bash
IPALOAD_DEBUG=1 ipaload install MyApp.ipa
```

Xoá email và token trước khi gửi log cho người khác. Bảng lỗi thường gặp nằm trong
[README](../README.md#xử-lý-lỗi-thường-gặp).
