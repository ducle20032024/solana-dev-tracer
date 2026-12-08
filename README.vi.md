[English](README.md) | [Tiếng Việt](README.vi.md)

# solana-dev-tracer

Truy vết tiền của ví dev token Solana: tiền từ đâu đến và đi về đâu, rồi vẽ thành bản đồ bong bóng tương tác, mở bằng trình duyệt, không cần mạng.

[![tests](https://github.com/ducle20032024/solana-dev-tracer/actions/workflows/tests.yml/badge.svg)](https://github.com/ducle20032024/solana-dev-tracer/actions/workflows/tests.yml)
![python](https://img.shields.io/badge/python-3.10%2B-blue)
[![license: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

![Bản đồ bong bóng mẫu, dựng từ dữ liệu giả](docs/sample-map.png)

*Dữ liệu mẫu: mọi địa chỉ trong ảnh đều là địa chỉ giả, không phải ví thật. Mở [`docs/sample-map.html`](docs/sample-map.html) bằng trình duyệt, hoặc tạo lại bằng `python tools/make_sample_map.py`.*

> Công cụ nghiên cứu, chỉ đọc. Chỉ đọc dữ liệu blockchain công khai. Không ký, không gửi giao dịch, không bao giờ cần private key hay seed phrase. **Không phải lời khuyên đầu tư.**

## Xây dựng cùng Grok

Tác giả không biết lập trình. Công cụ này được mô tả bằng lời thường rồi do các trợ lý dùng Grok viết, rà soát và kiểm thử, với test, CI và quét riêng tư làm cổng chặn (xem [docs/BUILT_WITH_GROK.md](docs/BUILT_WITH_GROK.md), bằng tiếng Anh). Khi chạy, cờ **tuỳ chọn** `--grok-explain` (mặc định tắt) nhờ Grok giải thích bản đồ đã xong bằng lời thường; xem [Tuỳ chọn: giải thích bằng Grok](#tuỳ-chọn-giải-thích-bằng-grok). Hướng dẫn một trang bằng tiếng Anh nằm ở [docs/GUIDE_EN.md](docs/GUIDE_EN.md).

## Vì sao / Công cụ làm gì

Rất ít vụ rug chỉ dùng một ví. Dev thường được cấp vốn, chia SOL ra nhiều ví mới, tung coin, rồi chuyển tiền vài bước tới sàn. Trên trình khám khối, lịch sử đó dài hàng trăm dòng. Công cụ này lần theo dòng tiền và gom các mối liên hệ lên một bản đồ.

- **Truy vết nhiều tầng, cả hai chiều.** Theo dõi SOL, WSOL, USDC và USDT: chiều vào là ai nạp vốn cho dev, chiều ra là tiền đi đâu. Một nhánh dừng khi gặp ví sàn đã biết, ví dịch vụ đã biết, ví hub bận rộn, hoặc chạm chốt an toàn.
- **Cờ và ví chung.** Luật gắn cờ (đỏ / cam / vàng) đánh dấu chia tiền ra nhiều ví mới, đường rút về sàn, ví ngủ lâu rồi hoạt động lại, khoản chuyển lớn gần đây, và ví nối với từ hai dev trở lên trong danh sách của bạn. Bạn có thể tự ghim hoặc ghi đè cờ.
- **Cảnh báo coin mới.** Khi dev đang theo dõi, hoặc ví trong cụm của dev, tạo token mới (pump.fun và các launchpad khác), sự kiện được ghi vào `alerts.csv`.
- **Bản đồ bong bóng và trang chủ, chạy không cần mạng.** Mỗi dev một bản đồ HTML, kèm bản tổng hợp, và `output/index.html` với cảnh báo, so sánh hai lần chạy và ô tìm ví. Bản đồ dùng [vis-network](https://visjs.github.io/vis-network/), mở được khi không có mạng.
- **Có bộ nhớ và giới hạn credit.** Lần sau chỉ tải giao dịch mới (cache SQLite). Công cụ giới hạn credit để bảo vệ gói Helius miễn phí. Trên Windows bấm đúp `run.bat`; Linux và macOS dùng `run.sh`.

## Bắt đầu nhanh

Cần **Python 3.10 trở lên**. Nên có khóa Helius ([dashboard.helius.dev](https://dashboard.helius.dev), gói miễn phí dùng để thử được). Không có khóa thì công cụ chuyển sang RPC công khai của Solana — rất chậm, chỉ hợp để chạy thử ngắn.

**Windows** (Command Prompt):

```bat
git clone https://github.com/ducle20032024/solana-dev-tracer.git
cd solana-dev-tracer
copy .env.example .env
notepad .env
run.bat
```

Trong `.env`, điền `HELIUS_API_KEY=` (hoặc `RPC_URL=`). Sau đó `run.bat` tự tạo `.venv`, cài thư viện và hiện menu.

**Linux / macOS:**

```bash
git clone https://github.com/ducle20032024/solana-dev-tracer.git
cd solana-dev-tracer
cp .env.example .env   # rồi điền HELIUS_API_KEY=
chmod +x run.sh && ./run.sh
```

`run.sh` tự tạo `.venv` nếu chưa có, và sao chép `.env.example` thành `.env` khi chưa có file `.env`. Không bao giờ đưa `.env` lên GitHub.

Ở lần chạy đầu, công cụ tạo `dev_wallets.json` và vài file khác từ các mẫu `*.example`. Hãy điền ví dev cần theo dõi vào `dev_wallets.json`. File mẫu chỉ chứa địa chỉ giả.

```json
{
  "<developer wallet address>": {"label": "Dev of token XYZ", "depth": 0}
}
```

Lệnh hay dùng (hoặc truyền cùng cờ cho `run.bat` / `run.sh`):

| Lệnh | Tác dụng |
|---|---|
| `python trace.py --open` | Truy vết mọi dev trong danh sách và mở trang tổng quan |
| `python trace.py --wallet <addr>` | Chỉ truy vết một ví dev |
| `python trace.py --holders <mint> --hours 72` | Quét holder một token |
| `python trace.py --offline` | Vẽ lại từ cache, không gọi mạng |
| `python trace.py --grok-explain` | Lưu thêm bản giải thích bằng lời thường của Grok cạnh mỗi bản đồ (tuỳ chọn, mặc định tắt; cần `XAI_API_KEY`) |
| `python trace.py --help` | Mọi tuỳ chọn |

Giao diện trên màn hình và hướng dẫn đầy đủ ([`docs/HUONG_DAN_CHI_TIET.md`](docs/HUONG_DAN_CHI_TIET.md)) viết bằng tiếng Việt.

## Cách hoạt động

```mermaid
flowchart LR
  A[Danh sách ví dev] --> B[RPC chỉ đọc]
  B --> C["Truy vết SOL, WSOL, USDC, USDT hai chiều"]
  C --> D{"Dừng ở sàn, dịch vụ đã biết, ví hub, hoặc chốt"}
  D --> E["Cờ, ví chung, cảnh báo coin mới"]
  E --> F["Bản đồ bong bóng HTML, chạy không cần mạng"]
```

Kết quả nằm trong `output/` (đã được git ignore): `index.html`, `tong_hop.html`, `vi_chung.csv`, `alerts.csv`, thư mục bản đồ từng dev, và báo cáo quét holder.

## Tuỳ chọn: giải thích bằng Grok

Mặc định dự án này **không gọi** API xAI hay Grok. Nếu thêm `--grok-explain`, sau khi lưu bản đồ, công cụ sẽ nhờ Grok (xAI) giải thích bản đồ bằng lời thường:

```bash
python trace.py --grok-explain              # tiếng Việt (mặc định)
python trace.py --grok-explain --grok-lang en
```

- **Cài đặt.** Điền `XAI_API_KEY=` trong `.env` (xem `.env.example`) hoặc đặt trong biến môi trường. `XAI_MODEL=` đổi model mặc định `grok-4.7`. Khóa không bao giờ bị in hay ghi log; nội dung lỗi được che khóa.
- **Dữ liệu gửi đi.** Một lệnh `POST` tới `https://api.x.ai/v1/chat/completions` với bản tóm tắt gọn của **dữ liệu on-chain công khai**: địa chỉ ví, số SOL, số bước (hop), số lượng và màu cờ của các ví và khoản chuyển lớn nhất. Request giới hạn khoảng 12 KB nên bản đồ lớn sẽ bị cắt bớt. **Không** gửi file nhãn, nhãn và ghi chú ví, lý do gắn cờ, đường dẫn máy, cài đặt chạy hay khóa. Mỗi lần gọi đều in một dòng thông báo trước.
- **Kết quả.** Một file Markdown cạnh bản đồ, ví dụ `output/<dev>/<bản đồ>.grok-vi.md`. Đó chỉ là cách đọc dữ liệu bằng lời thường, không phải bằng chứng.
- **Nếu có lỗi** (thiếu khóa, lỗi mạng, hết giờ, trả lời sai) thì bỏ qua phần giải thích, bản đồ không bị ảnh hưởng.
- Bộ test giả lập lời gọi HTTP. Tuỳ chọn này chưa được chạy thử với khóa xAI thật, nên hãy thử trước với một bản đồ nhỏ.

Phần còn lại của công cụ chỉ đọc dữ liệu chuỗi công khai qua RPC của bạn. Công cụ được thiết kế và viết với các trợ lý lập trình dùng Grok; kết quả là Python thuần, bạn có thể đọc và chạy trên máy mình.

Thư viện bên thứ ba: `vendor/vis-network.min.js` là [vis-network](https://github.com/visjs/vis-network), giấy phép kép Apache-2.0 và MIT.

## An toàn và quyền riêng tư

- **Chỉ để nghiên cứu, không phải lời khuyên đầu tư.** Kết quả không phải khuyến nghị mua hoặc bán token nào. "Ví chung", "chia tiền" và "nạp sàn" chỉ là mẫu hành vi, không phải bằng chứng. Hai dev có thể trùng ví nạp vốn tình cờ (ví dụ qua bot hay bridge phổ biến). Luôn kiểm tra lại trên trình khám khối trước khi kết luận.
- Khóa API chỉ để trong `.env` (đã được git ignore). `.env.example` chỉ có chỗ trống. Không đưa `.env` hay danh sách ví riêng lên GitHub (`dev_wallets.json` cũng được git ignore, tạo từ file mẫu ở lần chạy đầu).
- Bản đồ mẫu, dữ liệu test và file ví ví dụ trong kho này đã được làm giả hoặc gỡ thông tin thật. Đó không phải ví người dùng hay tên coin thật.
- Công cụ chỉ đọc dữ liệu chuỗi công khai qua RPC của bạn (Helius, RPC khác bạn tự đặt, hoặc RPC công khai của Solana). Không ký giao dịch, không xin private key. Lời gọi mạng duy nhất khác là `--grok-explain` tuỳ chọn, mặc định tắt, mô tả ở trên.
- Danh sách ví sàn và ví dịch vụ chỉ gồm địa chỉ có nguồn công khai. Địa chỉ nạp sàn chưa biết sẽ trông như ví thường. Độ phủ phụ thuộc gói RPC: gói miễn phí có thể chỉ quét một phần ví quá bận, và bản đồ ghi **CHƯA QUÉT HẾT** khi chạm chốt. Chỉ hỗ trợ Solana, và chỉ theo dõi chuyển SOL, WSOL, USDC, USDT.

## Kiểm thử và CI

```bash
pip install -r requirements-dev.txt
pytest -q
```

Mọi lời gọi RPC đều được giả lập: test chạy không cần mạng và không cần khóa. Trên cây mã này, bộ test cho **585 passed, 4 skipped**. Bốn test bị bỏ qua cần Playwright để kiểm tra bản đồ HTML; GitHub Actions không cài Playwright nên chúng cũng bị bỏ qua trên CI.

CI nằm ở [`.github/workflows/tests.yml`](.github/workflows/tests.yml): chạy `ruff check --select E9,F .` và `pytest -q` trên Python **3.10** và **3.12**.

## Hướng đi tiếp

Kho này chưa có file lộ trình riêng. Các bước hợp lý tiếp theo, không hẹn ngày:

- Giữ truy vết, cờ và bản đồ khớp với thay đổi của launchpad và API RPC.
- Tuỳ chọn: giao diện tiếng Anh (menu và hướng dẫn chi tiết hiện bằng tiếng Việt).
- Tuỳ chọn: thêm job CI trên Windows (CI hiện chỉ chạy Ubuntu).

## Giấy phép

[MIT](LICENSE). Copyright (c) 2026 ducle20032024. Bạn tự chịu rủi ro khi sử dụng.
