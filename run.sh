#!/usr/bin/env bash
# Tương đương run.bat cho Linux/macOS: có tham số -> chạy thẳng; không có -> menu (lặp lại tới khi chọn 0).
cd "$(dirname "$0")" || exit 1
[ -d .venv ] || { python3 -m venv .venv && .venv/bin/pip install -q -r requirements.txt; }
[ -f .env ] || cp .env.example .env
if [ $# -gt 0 ]; then exec .venv/bin/python trace.py --resume "$@"; fi
while true; do
  echo
  echo "  1. Chay tat ca: quet ban do (tiep tuc hang doi con do), kiem tra canh bao, cap nhat tong_hop.html"
  echo "  2. Chi kiem tra canh bao dev ra coin moi"
  echo "  3. Quet holder token (nhap CA)"
  echo "  4. Mo trang chu (output/index.html)"
  echo "  5. Chay tat ca: 1 -> 3 (tung CA) -> 2 -> mo trang chu (buoc loi van chay tiep)"
  echo "  6. Ho so dev + So sanh nhieu dong (vi chung giua cac token da quet holder)"
  echo "  0. Thoat"
  read -r -p "Chon 0-6: " c || exit 0
  case "$c" in
    1) .venv/bin/python trace.py --resume --total-budget 60 --alerts --menu-choice 1 ;;
    2) .venv/bin/python trace.py --merge-only --alerts --menu-choice 2 ;;
    3) read -r -p "Dia chi token (CA): " ca; ca="${ca//[[:space:]\"]/}"
       [ -z "$ca" ] && continue
       read -r -p "So gio (Enter = 72): " h
       .venv/bin/python trace.py --holders "$ca" --hours "${h:-72}" --menu-choice 3 ;;
    4) .venv/bin/python trace.py --index
       if command -v xdg-open >/dev/null; then xdg-open output/index.html >/dev/null 2>&1 &
       elif command -v open >/dev/null; then open output/index.html; fi ;;
    5) read -r -p "CA token cho lua chon 3 (cach nhau dau cach/dau phay, Enter = bo qua): " cas; cas="${cas//\"/}"
       read -r -p "So gio (Enter = 72): " h
       if [ -n "${cas// /}" ]; then .venv/bin/python trace.py --all --holders "$cas" --hours "${h:-72}"
       else .venv/bin/python trace.py --all --hours "${h:-72}"; fi
       if command -v xdg-open >/dev/null; then xdg-open output/index.html >/dev/null 2>&1 &
       elif command -v open >/dev/null; then open output/index.html; fi ;;
    6) read -r -p "Cac CA muon so sanh (cach nhau dau cach/dau phay, Enter = tat ca): " cas; cas="${cas//\"/}"
       .venv/bin/python trace.py --compare "$cas"
       if command -v xdg-open >/dev/null; then xdg-open output/so_sanh_nhieu_dong.html >/dev/null 2>&1 &
       elif command -v open >/dev/null; then open output/so_sanh_nhieu_dong.html; fi ;;
    0|q|Q) exit 0 ;;
    *) echo "Lua chon khong hop le" ;;
  esac
done
