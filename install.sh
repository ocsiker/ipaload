#!/usr/bin/env bash
# ipaload installer: usbmuxd + zsign + ipaload (in its own venv).
# Usage:  ./install.sh            install / update
#         ./install.sh --uninstall
set -euo pipefail

VENV="${IPALOAD_VENV:-$HOME/.venvs/ipaload}"
BIN_DIR="$HOME/.local/bin"
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

say()  { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!!\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31mxx\033[0m %s\n' "$*" >&2; exit 1; }

if [[ "${1:-}" == "--uninstall" ]]; then
  say "Gỡ ipaload (giữ lại zsign, usbmuxd và ~/.config/ipaload)"
  if [[ -x "$VENV/bin/ipaload" ]]; then "$VENV/bin/ipaload" auto disable || true; fi
  rm -rf "$VENV" "$BIN_DIR/ipaload"
  say "Xong. Xoá cả phiên đăng nhập/khoá: rm -rf ~/.config/ipaload ~/.local/share/ipaload"
  exit 0
fi

[[ -f "$SRC_DIR/pyproject.toml" ]] || die "Hãy chạy script trong thư mục mã nguồn ipaload."
[[ $EUID -eq 0 ]] && die "Đừng chạy bằng sudo; script sẽ tự hỏi sudo khi cần."

# 1. System packages
say "Cài gói hệ thống (usbmuxd, công cụ build)"
if command -v apt-get >/dev/null; then
  sudo apt-get update -qq
  sudo apt-get install -y usbmuxd libimobiledevice-utils libnotify-bin python3-venv python3-pip \
       git g++ make pkg-config libssl-dev zlib1g-dev
elif command -v dnf >/dev/null; then
  sudo dnf install -y usbmuxd libimobiledevice-utils libnotify python3 git gcc-c++ make \
       pkgconf-pkg-config openssl-devel zlib-devel
elif command -v pacman >/dev/null; then
  sudo pacman -S --needed --noconfirm usbmuxd libimobiledevice libnotify python git gcc make \
       pkgconf openssl zlib
else
  warn "Không nhận ra trình quản lý gói. Tự cài: usbmuxd, python3-venv, g++, make, openssl-dev."
fi
sudo systemctl enable --now usbmuxd 2>/dev/null || true

# 2. zsign
if command -v zsign >/dev/null; then
  say "Đã có zsign: $(command -v zsign)"
else
  say "Build zsign"
  tmp="$(mktemp -d)"
  git clone --depth 1 https://github.com/zhlynn/zsign.git "$tmp/zsign"
  make -C "$tmp/zsign/build/linux" -j"$(nproc)"
  sudo install -m755 "$tmp/zsign/bin/zsign" /usr/local/bin/zsign
  rm -rf "$tmp"
fi

# 3. Python
PY="${PYTHON:-python3}"
"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' \
  || die "Cần Python 3.10 trở lên."
say "Cài ipaload vào $VENV"
"$PY" -m venv "$VENV"
"$VENV/bin/pip" install -q --upgrade pip
"$VENV/bin/pip" install -q --upgrade "$SRC_DIR"

systemctl --user try-restart ipaload-auto.service 2>/dev/null || true

mkdir -p "$BIN_DIR"
ln -sf "$VENV/bin/ipaload" "$BIN_DIR/ipaload"
case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *) warn "$BIN_DIR chưa có trong PATH. Thêm dòng sau vào ~/.bashrc rồi mở terminal mới:"
     echo "    export PATH=\"\$HOME/.local/bin:\$PATH\"" ;;
esac

say "Hoàn tất: $("$VENV/bin/ipaload" --version)"
echo "Tiếp theo:  ipaload doctor   rồi   ipaload login --apple-id ban@icloud.com"
