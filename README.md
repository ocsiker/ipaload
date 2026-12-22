# ipaload — sideload file .ipa lên iPhone từ Linux (Apple ID miễn phí)

`ipaload` là công cụ dòng lệnh viết bằng Python. Nó đăng nhập Apple ID của bạn
(như Xcode), tự xin chứng chỉ phát triển và provisioning profile, ký lại IPA
bằng [zsign](https://github.com/zhlynn/zsign), rồi cài lên iPhone qua cáp USB.

```
ipaload install MyApp.ipa
```

## Cách hoạt động

1. **Anisette**: máy chủ Apple đòi các header "máy Mac thật". Giống SideStore,
   AltServer‑Linux và Impactor, ipaload lấy chúng từ một máy chủ
   [anisette‑v3](https://github.com/Dadoum/anisette-v3-server). Máy chủ này
   **không** thấy Apple ID hay mật khẩu của bạn. Nếu không chỉ định `--anisette`,
   ipaload tự thử lần lượt các máy chủ công khai (stikstore, sidestore, npeg…) và
   nhớ máy chủ chạy được cho lần sau.
2. **Đăng nhập Apple ID** qua GrandSlam (SRP‑6a + 2FA), lấy token
   `com.apple.gs.xcode.auth`.
3. **Developer services**: đăng ký UDID iPhone, tạo/tái dùng chứng chỉ
   (khoá riêng tạo trên máy bạn), tạo App ID `<bundle id gốc>.<TEAMID>`,
   tải provisioning profile.
4. **Ký** bằng zsign (bỏ app extension và Watch app, vì Apple ID miễn phí giới hạn App ID).
5. **Cài** qua usbmuxd bằng `pymobiledevice3` (dự phòng: `ideviceinstaller`).

## Cài đặt (Ubuntu/Debian)

```bash
# 1. usbmuxd để nói chuyện với iPhone qua USB
sudo apt install -y usbmuxd python3-venv git g++ make pkg-config libssl-dev
sudo systemctl enable --now usbmuxd

# 2. zsign
git clone https://github.com/zhlynn/zsign.git /tmp/zsign
make -C /tmp/zsign/build/linux
sudo install -m755 /tmp/zsign/bin/zsign /usr/local/bin/zsign

# 3. ipaload
#    a) giải nén gói và vào thư mục có file pyproject.toml
cd ~/Downloads && tar xzf ipaload-0.1.11.tar.gz && cd ipaload
#    b) tạo môi trường Python riêng (cần Python 3.10+)
python3 -m venv ~/.venvs/ipaload
#    c) cài ipaload + thư viện ("." = thư mục hiện tại)
~/.venvs/ipaload/bin/pip install .
#    d) cho phép gõ `ipaload` ở mọi nơi
sudo ln -sf ~/.venvs/ipaload/bin/ipaload /usr/local/bin/ipaload
#       (không dùng sudo: echo 'export PATH="$HOME/.venvs/ipaload/bin:$PATH"' >> ~/.bashrc && source ~/.bashrc)
ipaload --version

# 4. Kiểm tra mọi thứ (không đụng tới Apple ID)
ipaload doctor
```

Fedora/Arch: cài gói tương ứng (`usbmuxd`, `openssl-devel`/`openssl`, `gcc-c++`).
Một số bản Fedora cần `sudo update-crypto-policies --set DEFAULT:SHA1` thì
usbmuxd mới nhận máy.

## Chuẩn bị iPhone

1. Cắm cáp, mở khoá máy, bấm **Tin cậy máy tính này**. `ipaload devices` phải thấy máy.
2. iOS 16 trở lên: bật **Chế độ nhà phát triển** (Cài đặt → Quyền riêng tư & Bảo mật →
   Chế độ nhà phát triển). Nếu chưa thấy mục này, cài thử một app bằng ipaload
   trước, mục sẽ hiện ra.
3. Sau lần cài đầu: Cài đặt → Cài đặt chung → **Quản lý VPN & Thiết bị** →
   tin cậy Apple ID của bạn.

## Sử dụng

```bash
ipaload devices                    # liệt kê iPhone qua USB
ipaload info MyApp.ipa             # xem bundle id, extension, có bị mã hoá không
ipaload login --apple-id ban@icloud.com   # đăng nhập 1 lần (hỏi mật khẩu + mã 2FA)
ipaload install MyApp.ipa          # ký + cài lên iPhone đang cắm
ipaload install MyApp.ipa --udid 00008110-XXXX   # khi cắm nhiều máy
ipaload sign MyApp.ipa -o signed.ipa       # chỉ ký, không cài
ipaload appids list                # xem App ID và số lượt còn lại
ipaload certs list                 # xem chứng chỉ phát triển
ipaload certs revoke SERIAL        # thu hồi chứng chỉ
ipaload logout
```

Gia hạn app (mỗi 7 ngày): cắm máy và chạy lại `ipaload install MyApp.ipa`.
App ID và chứng chỉ được tái dùng nên không tốn lượt.

Tuỳ chọn hay dùng:

| Tuỳ chọn | Ý nghĩa |
|---|---|
| `--apple-id` | Email Apple ID (mặc định: lần đăng nhập trước) |
| `--anisette URL` | Máy chủ anisette khác, hoặc `local` (thử nghiệm: tạo anisette ngay trên máy bằng gói `Anisette`, không cần máy chủ) |
| `--bundle-id` | Đặt bundle id mới thay cho `<gốc>.<TEAMID>` |
| `--keep-extensions` | Giữ extension/Watch app (thường lỗi với Apple ID miễn phí) |
| `-o FILE` | Giữ lại IPA đã ký |

Biến môi trường: `IPALOAD_APPLE_ID`, `IPALOAD_APPLE_PASSWORD` (cho script, cẩn thận
lịch sử shell), `IPALOAD_ANISETTE`, `ZSIGN` (đường dẫn zsign), `IPALOAD_HOME`
(thư mục lưu trạng thái), `IPALOAD_EXTRA_CA` (CA của proxy công ty),
`IPALOAD_DEBUG=1` (in traceback đầy đủ).

## Giới hạn của Apple ID miễn phí

- App hết hạn sau **7 ngày**, phải cài lại để gia hạn.
- Tối đa **3 app** sideload cùng lúc trên một máy.
- Tối đa **10 App ID mới mỗi 7 ngày**. Mỗi app = 1 App ID (ipaload bỏ extension để tiết kiệm).
- Tối đa **2 chứng chỉ** phát triển. Nếu đã dùng hết (vd. AltStore/SideStore đang giữ),
  ipaload sẽ hỏi bạn thu hồi cái nào. Thu hồi làm app ký bằng chứng chỉ đó không mở được nữa.
- IPA tải thẳng từ App Store bị mã hoá FairPlay, không cài được. ipaload phát hiện và từ chối.
- App cần App Group, iCloud, Push… có thể mất các tính năng đó (bản này chưa đăng ký App Group).

## Bảo mật & quyền riêng tư

- Mật khẩu **không bao giờ** được lưu. Chỉ phiên đăng nhập (token, session key) được lưu ở
  `~/.config/ipaload/accounts/<hash>/session.plist`, quyền `0600`. `ipaload logout` để xoá.
- Khoá riêng của chứng chỉ nằm ở `~/.config/ipaload/accounts/<hash>/key.pem` (`0600`),
  không gửi đi đâu.
- Nên dùng một Apple ID phụ cho sideload.
- Tự chạy máy chủ anisette để không phụ thuộc bên thứ ba:
  ```bash
  docker run -d --restart always -p 6969:6969 dadoum/anisette-v3-server
  ipaload install MyApp.ipa --anisette http://127.0.0.1:6969
  ```

## Xử lý lỗi thường gặp

| Lỗi | Cách xử lý |
|---|---|
| Không kết nối được usbmuxd | `sudo systemctl start usbmuxd`, thử cáp khác |
| Không thấy iPhone | Mở khoá máy, bấm Tin cậy; `ipaload devices` |
| Apple từ chối đăng nhập (-22406) | Sai mật khẩu hoặc Apple ID chưa từng đăng nhập developer.apple.com |
| Anisette lỗi / timeout, hoặc bước "complete" treo rồi bị ngắt | Apple không tin máy chủ anisette đang dùng. Thử `--anisette https://ani.sidestore.io`, `https://ani.npeg.us`, `https://ani.sidestore.app` (danh sách đầy đủ: servers.sidestore.io/servers.json) hoặc tự chạy bằng Docker |
| Hết lượt tạo App ID | Chờ hết 7 ngày, hoặc tái dùng App ID cũ bằng `--bundle-id` |
| App mở ra thoát ngay | Tin cậy nhà phát triển, bật Developer Mode, kiểm tra IPA không bị mã hoá |
| `Mã -1 Unexpected response from IDMS` | Thường do email sai/không tồn tại hoặc máy chủ anisette có vấn đề |

## Đã kiểm thử những gì

- ✅ Test offline (`pytest tests/`): luồng đăng nhập SRP + 2FA + app token với máy chủ Apple giả
  lập; đọc IPA & phát hiện mã hoá; luồng `install` đầy đủ với Apple/iPhone giả lập
  (đăng ký máy, thu hồi chứng chỉ khi hết slot, tạo App ID, tái dùng ở lần chạy thứ 2);
  zsign ký thật một Mach‑O arm64.
- ✅ Chạy thật: lấy URL bag của gsa.apple.com và provisioning anisette với máy chủ Apple thật.
- Từ 0.1.8: theo thay đổi phía Apple (11/2026), ipaload luôn tự giới thiệu là `<MacBookPro17,1> <Mac OS X;27.2.1;26B131>` như isideload 0.6.x, mỗi request một kết nối mới, hỗ trợ resync anisette (hsc 434). Đặt `IPALOAD_SERVER_CLIENT_INFO=1` để dùng danh tính do máy chủ anisette báo.
- ⚠️ **Chưa** chạy với một Apple ID thật và iPhone thật (môi trường phát triển không có).
  Giao thức theo các dự án mã nguồn mở đang chạy được (AltSign, Sideloader, isideload).
  Nếu gặp lỗi, chạy lại với `IPALOAD_DEBUG=1` và gửi log (xoá email/token trước khi gửi).

Chạy test:

```bash
pip install pytest srp
ZSIGN=$(which zsign) ZSIGN_SAMPLE_MACHO=/tmp/zsign/test/dylib/bin/demo1.dylib pytest -q tests
```

## Cấu trúc mã

```
ipaload/
  cli.py          lệnh dòng lệnh
  session.py      ghép anisette + đăng nhập + cache token
  anisette.py     client anisette v3 (provisioning qua WebSocket)
  gsa.py          đăng nhập Apple ID (SRP, 2FA, app token)
  srp6.py         SRP-6a đúng từng byte như Apple dùng
  devservices.py  API developerservices2.apple.com
  certs.py        khoá riêng, CSR, chứng chỉ
  ipa.py          đọc Info.plist, phát hiện mã hoá FairPlay
  signer.py       gọi zsign
  device.py       liệt kê & cài app qua pymobiledevice3 / ideviceinstaller
```

Giấy phép: MIT.
