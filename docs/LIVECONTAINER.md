# Chạy nhiều hơn 3 app bằng LiveContainer

[LiveContainer](https://github.com/LiveContainer/LiveContainer) là một app chứa các app khác bên trong.
App bên trong không tính vào giới hạn 3 app và 10 App ID của Apple ID miễn phí.
Bản thân LiveContainer **có** tính là 1 app, nên bạn có tối đa 2 app cài trực tiếp + LiveContainer.

> **Trạng thái:** phần ký đã kiểm tra với file LiveContainer thật trên Linux.
> Phần chạy trên iPhone/iPad (nhất là iOS 27.2.x) chưa được kiểm chứng.

## Cài

1. Nếu máy đang có 3 app sideload, xoá bớt 1 app. Dữ liệu của app đó sẽ mất.
2. Cắm máy, mở khoá, rồi chạy:

   ```bash
   ipaload livecontainer
   ```

   Lệnh tự tải bản nightly chính thức, ký, cài, và chép chứng chỉ vào LiveContainer.
   Nếu hết lượt App ID, lệnh liệt kê các App ID cũ không còn app nào trên máy dùng để bạn chọn dùng lại.
3. Trên máy: mở LiveContainer → **Settings → Import Certificate** → Trên iPad/iPhone → LiveContainer →
   `ipaload-cert.p12`, nhập mật khẩu mà lệnh in ra.
4. **Settings → JIT-Less Mode Diagnose → Test JIT-Less Mode**. Phải báo "Test Passed".
5. Xoá `ipaload-cert.p12` trong ứng dụng Tệp, vì file này chứa khoá ký của bạn.

## Thêm app

```bash
ipaload livecontainer --add-only --add App1.ipa --add App2.ipa
```

Lệnh chép IPA vào thư mục của LiveContainer. Sau đó trong LiveContainer bấm **+** và chọn file.
IPA phải đã giải mã, giống khi cài trực tiếp. Có thể xoá file IPA trong Tệp sau khi thêm xong.

## Gia hạn mỗi 7 ngày

Nếu đã bật [tự gia hạn](TU-GIA-HAN.md) thì chỉ cần cắm cáp (dùng lại đúng bản LiveContainer đã cài).
Gia hạn tay và lấy bản mới: chạy lại `ipaload livecontainer`. Một lần này gia hạn cho mọi app bên trong; app và dữ liệu được giữ.
Nếu LiveContainer báo thiếu hoặc sai chứng chỉ, chạy `ipaload livecontainer --cert` rồi nhập lại.
Đừng xoá LiveContainer: xoá nó là mất toàn bộ app và dữ liệu bên trong.

## Hạn chế cần biết

- App bên trong không có thông báo đẩy và không có extension (widget, bàn phím, chia sẻ).
- Một số app không chạy được trong LiveContainer.
- Chạy nhiều app cùng lúc (multitask) không dùng được, vì ipaload bỏ extension để tiết kiệm App ID.
- **Các app bên trong đọc được dữ liệu của nhau.** Đừng để app ngân hàng hay app không đáng tin vào đó.
- Bản stable 3.8.0 bị báo lỗi văng mọi app trên iOS 27.2
  ([#1722](https://github.com/LiveContainer/LiveContainer/issues/1722)), nên ipaload mặc định dùng nightly.
  Đổi bằng `--channel stable`.
- Tài liệu của LiveContainer chỉ hướng dẫn AltStore/SideStore, nên đừng báo lỗi cho họ khi cài bằng ipaload.
