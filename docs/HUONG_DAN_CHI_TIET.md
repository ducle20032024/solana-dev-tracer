# dev-tracer – Truy vết dòng tiền ví dev Solana (bản đồ bong bóng)

> **Ghi chú bản công khai:** đây là hướng dẫn chi tiết gốc (tiếng Việt). Mọi địa chỉ ví và tên token ví dụ trong file này đã được thay bằng địa chỉ/tên giả. Phần lịch sử phiên bản mô tả các lần sửa; tài liệu rà soát nội bộ không có trong kho này. English overview: [README](../README.md).

Công cụ đọc danh sách ví dev trong `dev_wallets.json`, truy vết **nhiều tầng** dòng tiền SOL
(và WSOL / USDC / USDT) theo cả hai chiều:

- **Tiền vào (upstream)**: ai đã nạp vốn cho ví dev, rồi ai nạp cho ví đó…
- **Tiền ra (downstream)**: ví dev chuyển tiền đi đâu, rồi đi tiếp đâu…

Mặc định công cụ **không giới hạn số tầng**: mỗi nhánh đi tiếp cho tới khi gặp **ví sàn (CEX)** như
Binance, OKX, Bybit, Coinbase… (**gắn nhãn tên sàn và dừng**), hoặc không thể truy tiếp (hết giao dịch đủ
điều kiện, ví hub/dịch vụ…). Có các chốt an toàn để không chạy mãi (xem mục 3b). Kết quả là một **bản đồ bong bóng kiểu Bubblemaps** (file HTML mở bằng trình
duyệt, chạy offline), bấm vào từng bong bóng để xem chi tiết và mở link Solscan / GMGN.

Công cụ **có bộ nhớ**: lần chạy sau chỉ tải giao dịch mới và chỉ truy vết ví mới thêm.

> 🔒 Công cụ **chỉ đọc** dữ liệu blockchain. Không ký, không gửi giao dịch, không cần và không bao giờ
> dùng private key / seed phrase.

---

## 1. Cài đặt (Windows)

1. Cài **Python 3.10+** từ https://www.python.org/downloads/ (nhớ tick **"Add Python to PATH"**).
2. Giải nén thư mục `dev-tracer` vào chỗ bất kỳ, ví dụ `D:\dev-tracer`.
3. (Khuyên dùng) Lấy **Helius API key miễn phí**: đăng ký tại https://dashboard.helius.dev → tạo key.
   Sao chép file `.env.example` thành `.env`, mở bằng Notepad và điền:
   ```
   HELIUS_API_KEY=key_cua_ban
   ```
   Không có key vẫn chạy được bằng RPC công khai của Solana, nhưng **rất chậm** (bị giới hạn ~vài
   giao dịch/phút) – chỉ hợp để thử.
4. **Bấm đúp `run.bat`**. Lần đầu nó tự tạo môi trường và cài thư viện, sau đó chạy truy vết và mở bản đồ.

Cài thủ công (Windows / macOS / Linux):
```
python -m venv .venv
.venv\Scripts\activate          (macOS/Linux: source .venv/bin/activate)
pip install -r requirements.txt
python trace.py --open
```

## 2. Thêm ví dev

Mở `dev_wallets.json` và thêm ví theo đúng định dạng cũ:
```json
{
  "FakemuCHZqGQQmPtD93QD4F4SCsZt3JmwQhYYFP3fWHg": {"label": "Dev Token EXAMPLE_A", "depth": 0},
  "DiaChiViMoi...":                                 {"label": "Dev Token ABC", "depth": 0}
}
```
Lần chạy sau công cụ tự nhận ví mới; các ví cũ chỉ được cập nhật phần giao dịch mới.

## 3. Cách chạy

Mặc định **mỗi ví dev chạy riêng** (`--per-seed`): mỗi ví có giới hạn riêng, bản đồ riêng, rồi tự gộp
thành `output/tong_hop.html`. Mọi ví dev dùng chung bộ nhớ `data/cache.db`.

| Lệnh | Ý nghĩa |
|---|---|
| `python trace.py` | Chạy lần lượt tất cả ví dev, mỗi ví một bản đồ, cuối cùng gộp tổng hợp |
| `python trace.py --open` | Chạy xong mở `tong_hop.html` |
| `python trace.py --wallet <địa_chỉ>` | Chỉ chạy ví này (lặp `--wallet` được). Tổng hợp vẫn gộp mọi kết quả đã có |
| `python trace.py --merge-only` | Không tải gì, chỉ gộp lại `tong_hop.html` + `vi_chung.csv` từ các `output/<ví>/data.json` |
| `python trace.py --combined` | Kiểu cũ: 1 bản đồ chung `output/bubblemap.html` |
| `--max-depth all` (mặc định) | Không giới hạn tầng: đi tới khi gặp sàn / dịch vụ / hết đường. `--max-depth 4` = tối đa 4 tầng |
| `--max-nodes 1500` | Giới hạn mềm **mỗi ví dev** (không chia đều nữa). Chạm giới hạn → bản đồ ghi **"CHƯA QUÉT HẾT"** + số ví còn trong hàng đợi |
| `--time-budget 20` | Giới hạn mềm **mỗi ví dev** (phút, `0` = không giới hạn) |
| `--seed-max-sigs-scan 10000` | Ví dev: quét tối đa 10 000 chữ ký mới nhất |
| `--seed-detail-min-sol 0.5` | Ví dev bận rộn: chỉ tải chi tiết giao dịch có lệnh chuyển ≥ 0.5 SOL (xem mục 6) |
| `--seed-max-txs 3000` | Ví dev: trần số giao dịch tải chi tiết mỗi lần chạy |
| `--max-sigs 1000` / `--max-txs 150` | Ví trung gian: số chữ ký quét / giao dịch tải chi tiết |
| `--split-min-wallets 5 --split-window-min 10 --split-min-sol 0.05` | Nhận diện **CHIA TIỀN**: ví gửi cho ≥ 5 ví trong 10 phút, mỗi lệnh ≥ 0.05 SOL → theo **tất cả** ví nhận (bỏ qua `--top`) |
| `--hub-counterparties 40 --hub-tx-per-day 200` | **HUB** chỉ khi **> 40 đối tác VÀ > 200 giao dịch/ngày** (cả hai) |
| `--resync-hours-seed 2` | Ví dev: lấy giao dịch mới nếu lần cập nhật trước cách > 2 giờ |
| `--watch-list watch.txt --resync-hours-watch 1` | Ví theo dõi sát: cập nhật lại sau 1 giờ. Ví cờ ĐỎ tự vào danh sách |
| `--resync-hours 12` | Ví trung gian: cập nhật lại sau 12 giờ |
| `--flags flags.csv --flag-rules flag_rules.json` | Ghim tay cờ · ngưỡng các luật gắn cờ (mục 4b) |
| `--direction in/out/both`, `--min-sol 0.1`, `--top 10` | Chiều truy vết, ngưỡng đối tác, số đối tác lớn nhất mỗi chiều |
| `--no-stables`, `--refresh`, `--offline` | Bỏ USDC/USDT · quét lại từ đầu · vẽ lại từ bộ nhớ không cần mạng |

Việc cập nhật lại (resync) **chỉ xảy ra khi bạn chạy tool** – không có tác vụ chạy ngầm tự động.

### 3b. Khi nào một nhánh dừng?

| Lý do | Ý nghĩa |
|---|---|
| Ví sàn CEX | Gặp ví sàn đã biết (`data/cex_wallets.json`) → gắn tên sàn, không đi tiếp |
| Dịch vụ đã biết | Ví bot / bridge / airdrop trong `labels/services.json` → dừng ngay |
| Nhãn riêng: dừng | Ví bạn gắn `type: "stop"` trong `custom_labels.json` |
| **HUB – soi tay** | Ví trung gian có > 40 đối tác **và** > 200 giao dịch/ngày → dừng, ghi vào `hub_review.csv` để bạn tự kiểm tra |
| Không còn giao dịch đủ điều kiện | Không có chuyển tiền ≥ `--min-sol` (ngoài swap) |
| Chỉ nối vào ví đã có | Các đối tác đều đã có trên bản đồ (vòng lặp / ví chung) |
| Chạm `--max-nodes` / `--time-budget` | Chốt an toàn mỗi ví dev → "CHƯA QUÉT HẾT"; chạy lại để quét tiếp (dữ liệu đã nhớ) |
| Lỗi tải dữ liệu | RPC lỗi tạm thời, chạy lại để bổ sung |

Không bao giờ thăm lại một ví hai lần trong cùng một ví dev (tránh vòng lặp vô hạn).
Với `run.bat` thêm tham số như thường: `run.bat --wallet <địa_chỉ>`; `run.bat --merge-only`.
Bấm **Ctrl+C** để dừng giữa chừng – vẫn xuất kết quả với dữ liệu đang có.

## 4. Kết quả (thư mục `output/`)

- `output/<tên-ví-dev>_<4 ký tự đầu>/<YYYYmmdd_HHMM>.html` – **bản đồ chi tiết từng ví dev** (mỗi lần chạy một
  file mới, giữ lịch sử) + `data.json` (bản mới nhất, dùng để gộp) + `bao_cao_nodes.csv`, `bao_cao_edges.csv`,
  `bao_cao_summary.csv`, `hub_review.csv`.
  - Bảng trái = **hộp thông tin**: SOL vào/ra của ví dev, số ví trên bản đồ, số cụm chia tiền, số chữ ký đã
    quét, và **ĐÃ QUÉT HẾT / CHƯA QUÉT HẾT** (lý do + số ví còn trong hàng đợi).
- `output/tong_hop.html` – **bản tổng hợp**: chỉ ví dev, ví chung (★ nối ≥ 2 ví dev) và ví sàn. Bảng trái có
  ô tick từng ví dev (nhớ trạng thái), nút **"Chỉ hiện ví chung"**, link **"chi tiết ↗"** mở bản đồ chi tiết
  của ví dev đó. Cạnh = tóm tắt "tầng · SOL".
- `output/vi_chung.csv` – ví xuất hiện dưới ≥ 2 ví dev: tầng theo từng ví dev, SOL theo từng ví dev, cờ.
- `output/hub_review.csv` – mọi ví HUB cần soi tay (link Solscan/GMGN).
- Trên mọi bản đồ: nút **☰ Thu gọn / Mở rộng** ẩn/hiện các bảng bên; kích thước bong bóng ∝ SOL vào+ra;
  🔴 ví dev · 🟡 ví sàn · 🔵🟢🟪⚪ tầng 1/2/3/4+ · ⚫ HUB; **viền trắng ★** = ví chung; **viền cam nét đứt ✂
  "CHIA TIỀN n ví · X SOL"** = cụm chia tiền; **viền đỏ/cam/vàng đậm** = ví có cờ (rê chuột để xem lý do).
  Bấm bong bóng/cạnh để xem chi tiết, link Solscan/GMGN.

### 4b. Cờ cảnh báo – tính theo LUẬT mỗi lần chạy

Cờ được **tính lại từ dữ liệu hiện tại** mỗi lần chạy (và khi `python trace.py --merge-only`). Ví không còn
khớp luật nào sẽ **tự hạ cấp / bỏ cờ**; nhiều luật cùng khớp → lấy mức cao nhất.

| Mức | Luật (tên trong `flag_rules.json`) |
|---|---|
| 🔴 Đỏ | `dev_out_gt_in`: ví dev tổng ra > **5×** tổng vào · `reactivated`: ví hoạt động lại sau > **30 ngày** im · `recent_big_from_dev`: ví nhận ≥ **10 SOL** từ ví dev trong **7 ngày** qua |
| 🟠 Cam | `split`: chia tiền (≥ **5** ví trong **10 phút**, mỗi lệnh ≥ 0.05 SOL) · `cex_deposit`: ví nạp vào sàn ở tầng ≤ **5** · `shared`: ví chung xuất hiện dưới ≥ **2** ví dev |
| 🟡 Vàng | `hub`: HUB cần soi tay · `not_fully_scanned`: bản đồ ví dev chưa quét hết (cờ đặt lên ví dev) |

- **`flag_rules.json`** – mọi ngưỡng trên (số in đậm) + `level` + `enabled` cho từng luật; sửa rồi chạy
  `--merge-only` để tính lại ngay. Ngưỡng chia tiền ở đây cũng là mặc định cho `--split-*`.
- **`flags.csv`** – chỉ để **ghim tay / ghi đè**, luôn thắng luật: `address,level,reason,date` với
  `level` = `red` / `orange` / `yellow` / `ignore` (`ignore` = tắt mọi cờ của ví đó). Dòng bắt đầu `#` là ghi chú.
- **`output/flags_current.csv`** – cờ hiện tại: address, label, level, **source** (`luật` / `ghim tay`),
  **rules** (tên luật khớp), reason.
- Trên bản đồ: viền đỏ/cam/vàng đậm; phần **"🚩 Ví có cờ"** đầu bảng phải ghi nguồn: "⚙ luật: …" hoặc
  "📌 ghim tay"; rê chuột lên bong bóng cũng thấy.
- **`watch.txt`** – dòng bạn tự thêm được giữ nguyên; tool tự ghi lại khối "TỰ ĐỘNG" = các ví cờ đỏ hiện tại
  (cập nhật lại sau `--resync-hours-watch` giờ).
- `flags_suggested.csv` của bản trước đã bỏ (luật áp dụng trực tiếp).

## 5. Nhãn ví sàn, dịch vụ & nhãn riêng

- `data/cex_wallets.json` – ví nóng các sàn **kèm nguồn kiểm chứng**.
- `labels/services.json` – ví dịch vụ (bot, bridge, airdrop…) → dừng nhánh. **Chỉ nhận dòng có `source`**
  (nguồn công khai). Hiện có ví thu phí Trojan (nguồn: DefiLlama dimension-adapters).
- `data/custom_labels.json` – **nhãn của bạn** (ưu tiên cao nhất):
  ```json
  {"labels": {
     "DiaChi1...": {"label": "Binance deposit", "type": "cex", "exchange": "Binance"},
     "DiaChi2...": {"label": "Ví OTC",          "type": "stop"},
     "DiaChi3...": {"label": "Ví phí bot",      "type": "ignore"},
     "DiaChi4...": {"label": "Ví ruột dev X",   "type": "wallet"}
  }}
  ```

## 6. Công cụ lọc nhiễu thế nào?

- Bỏ qua giao dịch **swap/mua bán** (pump.fun, PumpSwap, Jupiter, Raydium, Orca, Meteora…).
- Bỏ qua tài khoản **không phải ví người** (pool, PDA, token account…) – kiểm tra chủ sở hữu trên chain.
- Bỏ qua program hệ thống, Jito tip, ví đốt, tiền bụi (< 0.001 SOL) và đối tác có tổng < `--min-sol`.
- **Ví dev bận rộn (lọc trước rẻ):** với tối đa 10 000 chữ ký mới nhất, tool gọi **Helius Enhanced
  Transactions** (`POST /v0/transactions`, 100 chữ ký/lần – rẻ hơn nhiều so với 100 lần `getTransaction`) để
  lấy danh sách chuyển SOL/USDC/USDT của từng giao dịch, lưu vào bảng `sig_hints` (chỉ làm 1 lần). Sau đó chỉ
  tải chi tiết (`getTransaction`) cho: giao dịch có lệnh chuyển của ví dev ≥ `--seed-detail-min-sol` (không
  phải swap) **+** giao dịch thuộc cụm chia tiền (xuống tới 0.05 SOL) **+** 10 giao dịch cũ nhất (lúc nạp vốn)
  **+** giao dịch Helius không trả gợi ý (an toàn). Không có Helius → không lọc trước được, dùng cách cũ
  (giao dịch cũ nhất + mới nhất trong `--max-txs`).
- Ví trung gian nhiều giao dịch: chỉ tải các giao dịch cũ nhất và mới nhất trong `--max-txs`.

## 7. Bộ nhớ

`data/cache.db` (SQLite): chữ ký theo ví, giao dịch đã phân tích, gợi ý lọc trước, chủ sở hữu tài khoản.
Xoá file = quên hết. Không chứa API key.

## 8. Lưu ý / giới hạn

- RPC công khai của Solana giới hạn rất gắt `getTransaction` → nên dùng Helius (free ~1 triệu credit/tháng).
  Nếu key Helius hết hạn mức, công cụ tự chuyển sang RPC công khai và báo trên màn hình.
- Danh sách ví sàn không thể đầy đủ (sàn có hàng nghìn ví nạp/rút). Ví nạp tiền riêng của từng người dùng
  (deposit address) không có nhãn → sẽ hiện như ví thường; nếu bạn biết, thêm vào `custom_labels.json`.
- Chỉ truy vết SOL/WSOL/USDC/USDT. Tiền đi qua bridge, swap sang token khác, mixer… sẽ không thấy.
- Kết quả là **gợi ý điều tra**, không phải kết luận. Luôn kiểm tra lại trên Solscan.

## 9. Test

```
python -m pytest -q
```

## Cập nhật v4
- `--time-budget` mặc định 60 phút, như nhau cho mọi ví dev.
- `--resume`: đi tiếp hàng đợi còn dở đã lưu (data/cache.db, bảng bfs_state). Ví đã mở rộng được dựng lại từ bộ nhớ, không gọi RPC và không tính vào thời gian.
- Ví dev lịch sử dài: mỗi lần chạy xét thêm `--seed-max-sigs-scan` chữ ký cũ hơn (tối đa 30000), con trỏ lưu trong cache. HTML ghi % lịch sử đã quét và số ví còn chờ.
- `--service-tx-per-day 5000`: ví > 5000 giao dịch/ngày được gắn "DỊCH VỤ (nghi)" và dừng nhánh. Ví dịch vụ, sàn và hub không tính vào luật ví chung và luật chia tiền.
- labels/services.json nhận thêm mục `"note": "tự phát hiện, cần xác minh"` (thay cho `source`).
- HTML: dòng thống kê lọc trước gồm số giao dịch bỏ qua, số đã tải chi tiết và số lượt gọi RPC tiết kiệm được.

## Cập nhật v5: cảnh báo dev ra coin mới
**run.bat** có menu (bấm đúp):
1. **Chạy tất cả**: quét bản đồ, tự đi tiếp hàng đợi còn dở (`--resume`), kiểm tra cảnh báo, cập nhật `tong_hop.html`.
2. **Chỉ kiểm tra cảnh báo dev ra coin mới**: nhanh, chỉ tải giao dịch mới kể từ lần kiểm tra trước.

Chạy kèm tham số thì bỏ qua menu và chạy thẳng như trước, ví dụ `run.bat --wallet DIA_CHI`. Dòng lệnh tương ứng là `python trace.py --resume --alerts` (lựa chọn 1) và `python trace.py --merge-only --alerts` (lựa chọn 2).

**Tín hiệu** (đổi ngưỡng trong `flag_rules.json` → `"alerts"`):
| Tín hiệu | Mức |
|---|---|
| Ví theo dõi tạo token mới (pump.fun Create/CreateV2 hoặc InitializeMint do ví ký) | ĐỎ |
| Tạo pool / thêm thanh khoản (Raydium AMM v4/CPMM/CLMM/LaunchLab, Meteora DLMM/DAMM/DBC, PumpSwap, pump.fun migrate) | ĐỎ |
| Mua trong ≤ 10 phút sau khi token được tạo; ≥ 2 ví mạng lưới cùng mua sớm 1 token = MẠNH | ĐỎ |
| Ví mới/trống nhận ≥ 1 SOL từ ví mạng lưới: tự thêm vào bản đồ (🔔 Ví mới, nối với ví gửi) | CAM |
| Gom tiền: ≥ 3 ví mạng lưới gửi cho cùng 1 ví trong 60 phút | CAM |
| Hoạt động lại sau > 30 ngày im (cùng ngưỡng với luật cờ `reactivated`) | ĐỎ |
| Chia tiền rồi mua: ≥ 2 ví nhận từ cùng 1 cụm chia tiền cùng mua 1 token = MẠNH | ĐỎ |

**Danh sách theo dõi** gồm ví dev, ví cờ đỏ/cam trong `output/flags_current.csv`, `watch.txt`, ghim tay trong `flags.csv` và ví nhận từ cụm chia tiền (để bắt luật "chia tiền rồi mua"). Ví sàn, ví dịch vụ và hub không được theo dõi. Lần đầu mỗi ví chỉ xét 24 giờ qua. Con trỏ của từng ví được lưu trong `data/cache.db`, lần sau chỉ tải giao dịch mới, và không bao giờ báo trùng (khoá = chữ ký + tín hiệu).

**Kết quả:**
- `output/alerts.csv`: cộng dồn, giờ UTC+7, gồm mức, tín hiệu, ví, token, SOL, ví dev gốc, đường đi, link Solscan và cột "mạnh".
- `tong_hop.html` có mục "🔔 Cảnh báo mới" ở đầu. Ví có cảnh báo trong 7 ngày qua có viền hồng nét đứt.
- `output/run_log.csv`: mỗi lần chạy ghi giờ, lựa chọn, số ví, số cảnh báo mới, số lỗi.

Ô **"Ví sàn (CEX)"** trên thanh trên cùng ẩn/hiện mọi ví sàn, có tác dụng ở cả bản đồ từng ví dev và `tong_hop.html`, và được nhớ khi mở lại file. Ô này chỉ đổi phần hiển thị: cờ, cảnh báo và CSV vẫn tính ví sàn.

`--resume`: khi hết thời gian, tool lưu toàn bộ hàng đợi cùng con trỏ lịch sử ví dev. Lần sau chạy tiếp đúng chỗ đó với đủ 60 phút mới, không mở rộng lại ví đã xong (ví cũ dựng lại từ bộ nhớ, không gọi mạng, không tính giờ). Hết hàng đợi thì trạng thái dở được xoá và HTML ghi ĐÃ QUÉT HẾT.

**Hạn chế đã biết**
- Dev rút tiền qua sàn CEX sang một ví hoàn toàn mới thì KHÔNG bắt được, vì đường đi bị cắt ở sàn.
- Mua sớm có thể là bot sniper. Chỉ nên coi trọng khi có từ 2 tín hiệu trở lên (cột "mạnh") hoặc ví nằm sâu trong mạng lưới dev.
- Cảnh báo chỉ thấy ví trong danh sách theo dõi. Ví mạng lưới không có cờ đỏ/cam thì không được kiểm tra.

## Cập nhật v7: ít nhiễu hơn, quét nhanh hơn (hiệu chỉnh trên dữ liệu mẫu)

**CÁCH CẬP NHẬT (an toàn, không mất dữ liệu):** giải nén gói mới rồi **chép đè** lên thư mục cũ.
Gói KHÔNG chứa `output/`, `data/cache.db`, `flags.csv`, `watch.txt`, `dev_wallets.json`, `flag_rules.json`,
`data/custom_labels.json` – chỉ có bản mẫu `*.example.*`. Vì vậy chép đè không ghi đè dữ liệu / bộ nhớ / ví dev / cờ ghim tay /
ngưỡng bạn đã sửa. Lần chạy đầu, file nào còn thiếu sẽ được tạo từ bản mẫu. **Giữ nguyên thư mục `data/` và `output/`.**
(Gói `-with-key` có thêm `.env` chứa API key.)

Thay đổi (các con số dưới đây chỉ là VÍ DỤ MINH HOẠ, không phải số liệu thật):
1. **Tự dọn `alerts.csv`** mỗi lần chạy cảnh báo (ví dụ: 500 -> 420 dòng): bỏ dòng trùng chữ ký + tín hiệu, gộp, đánh giá lại.
   `run_log.csv` thêm cột `thoi_luong_phut`, `canh_bao_phut`, `theo_vi_dev` (phút từng ví dev); file cũ được nâng cấp tại chỗ.
2. **Bot bắn tỉa**: ví KHÔNG nối tới ví dev nào mà mua sớm ≥ 5 token khác nhau trong 7 ngày -> mức **Vàng**, không bao giờ MẠNH
   (`alerts.sniper_min_tokens / sniper_window_days / sniper_level`). Ví dụ: mua sớm đỏ 300 -> 180 (120 dòng của vài ví bot -> vàng).
   Cụm ví của dev (vd. EXAMPLE_C) KHÔNG bị hạ dù mua rất nhiều token.
3. **Chỉ ra mắt thật**: pump.fun create / migrate, Raydium AMM v4 `initialize2`, Raydium CPMM `initialize`, Meteora DAMM/DAMM v2/DLMM
   tạo pool, PumpSwap `create_pool`. Thêm thanh khoản / mở vị thế CLMM-DLMM -> chỉ ghi vào `output/lp_info.csv`.
   Token mới phải là token thật (decimals > 0, không phải NFT). Ví dụ: pool 20 -> 4, token mới 30 -> 8.
4. **Hoạt động lại**: > 90 ngày; **cam** khi đứng một mình, **đỏ** chỉ khi đi kèm một luật đỏ khác (`reactivated.level_alone`).
   Ví dụ: cờ đỏ 100 -> 10 (nếu chỉ đổi 90 ngày mà vẫn để đỏ: 60). File `flag_rules.json` cũ còn 30 ngày -> tự dùng 90
   (muốn giữ 30: thêm `"_phien_ban": 2`).
5. **Chia tiền rồi cùng mua**: 1 cảnh báo / token / ví dev, gộp mọi cụm chia tiền và cập nhật tại chỗ khi có thêm ví mua (ví dụ: 40 -> 35).
6. **NẠP SÀN (nghi)**: ví chuyển ≥ 90% tiền nhận vào 1 sàn đã biết trong 24h -> coi như ví sàn, dừng (vd. Fake…Dep1 -> Binance).
   **PHÂN PHỐI**: ví ≥ 40 đối tác + dòng tiền lệch -> chỉ đi tiếp 10 nhánh nhiều SOL nhất.
   **Ví chung**: bỏ qua nếu MỌI ví dev chỉ chạm tới ở tầng > 5 qua ví trung chuyển (`shared.ignore_weak / weak_beyond_hop / via_min_links`):
   ví dụ: phần lớn ví chung của một ví dev mẫu (EXAMPLE_A) là kết nối yếu kiểu này.
7. **Hàng đợi ưu tiên**: ví nhiều SOL trước -> ví có cờ/cảnh báo -> tầng thấp; nhánh < 1 SOL vẫn hiện nhưng không đi tiếp
   (trừ ví nhận từ cụm chia tiền); tối đa 1000 ví chờ / ví dev (thừa -> bỏ nhánh ít SOL nhất); lưu cùng `--resume`.
   Tham số: `--child-min-sol`, `--queue-cap`, `--distributor-links`, `--distributor-children`.

## v8 (sửa lỗi sau khi chạy thử v7)
- Pool: pump.fun chỉ tính lệnh `migrate`/`migrateV2` thật (bỏ `MigrateBondingCurveCreator` – chỉ đổi creator, không tạo pool). Dòng cũ tự chuyển sang lp_info.csv ở lần chạy sau.
- Nhánh nhỏ: tầng 1–2 dùng ngưỡng 0.1 SOL (`--child-min-sol-near`, `--near-hops`), sâu hơn 1 SOL (`--child-min-sol`). Bản đồ mới nhỏ hơn bản đã lưu thì GỘP ví cũ vào (đánh dấu "từ bản đồ lần trước"); `--fresh-map` để thay hẳn.
- Dòng báo cáo alerts.csv: số cảnh báo mới THẬT + chênh lệch dòng (sau − trước).
- Theo dõi thêm: ví có cảnh báo hoặc từng có cờ đỏ/cam trong 30 ngày (`alerts.watch_recent_days`) + mọi ví mua trong nhóm chia-tiền-rồi-mua.
- Chia thời gian động: quỹ = `--time-budget` × số ví dev; ví xong sớm nhường thời gian, ví còn dở được chạy tiếp (resume) trong phần dư.
- Mua sớm: chỉ ĐỎ khi ví mua nối ví dev HOẶC token do ví mạng lưới/theo dõi tạo; còn lại vàng (`alerts.early_buy_unlinked_level`, đặt "red" để tắt). Lọc bot bắn tỉa giữ nguyên.

## v9 (sửa lỗi sau khi chạy thử v8)
- Chia-tiền-rồi-mua: gộp theo (ví gửi + token) hoặc (token + ví dev gốc giao nhau) – hết dòng trùng khi ví dev trở thành "ví chung". Tự dọn ở lần chạy sau.
- Nhóm mua không tính bot bắn tỉa / ví chỉ có mua sớm vàng; cần ≥ 2 ví còn lại. Ví nhận từ cụm chia tiền của ví dev được coi là CÓ nối ví dev (mua sớm đỏ).
- Bước cảnh báo: bỏ bot bắn tỉa khỏi danh sách theo dõi (trừ ví dev / watch.txt / ghim tay); không tra tuổi token cho bot đã biết; giới hạn `alerts.alert_time_budget_min` (mặc định 15 phút) – hết giờ lưu ví kế tiếp, lần sau kiểm tra tiếp từ đó (ví dev luôn kiểm tra trước).
- Menu 1 dùng `--total-budget 60`: bản đồ 42 phút (chia động) + cảnh báo ≤ 15 phút + 3 phút dư.
- `--max-queue-depth 12`: ví sâu hơn 12 tầng hiện như lá "Dừng: quá sâu" (0 = không giới hạn).
- % lịch sử: chỉ 100% khi đã tới giao dịch đầu tiên của ví dev; chưa tới thì ghi rõ "chưa tới giao dịch đầu tiên".
- hub_review.csv: thêm dòng "NGHI VÍ CHI TRẢ / DỊCH VỤ" cho ví cấp tiền ≥ 10 ví mới (chỉ để soi tay, không tự gắn nhãn).

## v10 (luôn ghi run_log, gộp lệnh mua, độ phủ)
- **run_log.csv luôn có dòng cho lựa chọn 1 / 2**: khi bắt đầu ghi dòng `đang chạy`, xong mỗi ví dev cập nhật lại; kết thúc
  chốt `ok` / `bị dừng (Ctrl+C)` / `bị dừng giữa chừng` / `lỗi: …` (kể cả khi lỗi bất ngờ). Nếu còn dòng `đang chạy` = cửa sổ bị đóng / máy tắt.
- Cột mới: `trang_thai`, `vi_da_kiem_tra` (vd 40/100), `dung_tai` (ví / ví dev đang làm dở), `so_request` (RPC + enhanced), `ma_lan_chay`.
  File run_log cũ được nâng cấp tự động (dòng cũ giữ nguyên). File đang mở bằng Excel -> ghi vào `run_log_moi.csv`.
- Bản đồ + data.json của mỗi ví dev được lưu ngay khi ví đó xong; bước cảnh báo lưu chỗ dừng mỗi 10 ví và khi Ctrl+C -> lần sau đi tiếp.
- **Gộp lệnh mua sớm**: ví nối ví dev -> 1 dòng / ví + token ("N lệnh mua · tổng X SOL"); ví khác -> gộp các lệnh cùng token cách nhau ≤ 60 giây
  (`alerts.buy_collapse_s`, tắt bằng `alerts.aggregate_buys: false`). Cột chu_ky của dòng gộp = `sig:sol:ts+sig:sol:ts`, chạy lại không cộng trùng.
- Cuối bước cảnh báo in **Độ phủ**: đã kiểm tra X/Y ví, dừng tại ví nào, còn bao nhiêu, tổng request.

## v11 – Lựa chọn 3: Quét holder token (dùng cho MỌI token Solana)
`run.bat` -> 3 -> dán CA (+ số giờ, Enter = 24). Dòng lệnh: `python trace.py --holders <MINT> [--hours 24]`.
- Lấy holder (chỉ đọc): getProgramAccounts (đủ, chỉ owner+số dư) -> Helius DAS getTokenAccounts -> getTokenLargestAccounts (top 20). Xét tối đa 300 ví lớn nhất.
- Loại trừ: LP / pool / chương trình (ví chủ không phải ví thường), sàn CEX (nhãn), địa chỉ đốt.
- Nối với bản đồ ví dev (data.json): ví dev / hop N / đường đi; holder lớn chưa nối -> tra ví cấp tiền 1 bước (nhớ trong cache.db)
  -> "ví mới nối qua ví cấp tiền" nếu ví cấp tiền nằm trong bản đồ. Token không liên quan dev: vẫn gom **cụm cùng ví cấp tiền**.
- Gom / xả trong N giờ: đọc giao dịch của tài khoản token (mua/bán/chuyển vào/ra, SOL chi/thu). Ví: gom / xả / giữ;
  nhóm (theo dev, theo hop, theo cụm, top 50): nhóm đang gom / nhóm đang xả / đứng yên. Ngưỡng ở `flag_rules.json` -> `holders`.
- Kết quả: `output/holders/<SYMBOL>/<thời gian>.csv`, `_tom_tat.txt`, `.html` (xanh = gom, đỏ = xả, xám = giữ; to = % cung; lọc theo dev/cụm; link Solscan/GMGN).
- Tối đa ~10 phút (`holders.budget_min`), có dòng run_log (lựa chọn 3). Chỉ là dữ liệu – không phải lời khuyên mua/bán.

## v12 – Quét holder: dễ hiểu hơn, gom DẦN theo ngày, so sánh các lần quét
- Mặc định xét **72 giờ (3 ngày)**, đo mua/bán cho top 100 + ví liên kết + nhóm; đọc giao dịch theo trang tới khi phủ đủ 3 ngày (tối đa 300 / ví).
- Mỗi ví & mỗi nhóm có **thay đổi theo ngày** (ngày 1 = cũ nhất) và nhãn **gom dần / xả dần** (tăng/giảm ở ≥ 2 ngày).
- **Độ mạnh liên kết**: mạnh (≤ 2 bước tới ví dev), vừa (3–4), yếu (≥ 5 – chỉ tham khảo, tách riêng, không tính vào kết luận nhóm dev).
  Đường đi lấy RIÊNG theo từng bản đồ dev (trước đây có thể gán đường của EXAMPLE_C cho EXAMPLE_A).
- **Ví cấp tiền là dịch vụ/bot** (≥ 500 giao dịch/ngày hoặc nhãn sàn/dịch vụ) -> cảnh báo, KHÔNG gom thành nhóm. Tra thêm bước 2 cho 20 holder lớn nhất.
- Sửa lỗi: swap trả bằng WSOL trước đây bị tính là "chuyển vào/ra" -> nay là mua/bán đúng, có giá mua TB (SOL / 1 triệu token).
- Ví dev / ví bản đồ / người tạo token đang giữ token nhưng ngoài top vẫn được liệt kê (không tốn thêm request).
- Ngày nhận token lần đầu, ví mới vào top theo ngày, ví mới tạo (nghi chia ví gom).
- Mỗi lần quét được lưu trong cache.db -> lần sau so sánh: thay đổi từ lần trước, ví mới vào top, % nguồn cung của nhóm qua các lần quét.
- Tóm tắt mở đầu bằng 3–6 câu kết luận 🟢/🔴/⚪; HTML có thẻ nhóm (mũi tên, % cung, biểu đồ cột theo ngày, đường % qua các lần quét),
  chú thích rõ, bấm ví -> 1 câu giải thích. HTML nhẹ (~20–80 KB; thư viện vẽ dùng chung output/holders/vis-network.min.js).

## v13 – Quét holder: tách MUA thật / DỒN VÍ, kiểm tra giá, tóm tắt gọn
- Kết luận gom / xả chỉ dựa trên **mua/bán thật** (swap). Nhận/chuyển token giữa các ví báo riêng là **dồn ví**
  (🔵 nhận chuyển / 🟠 chuyển đi), kèm **ví gửi nhiều nhất** và ví đó là gì (ví dev / trong bản đồ / holder #N / ví ngoài top).
- Giá pool (SOL / 1 triệu token) lấy từ ví pool lớn nhất (1 request). Lệnh có giá lệch > 5 lần -> SOL vào cột `sol_khong_ro`,
  không tính vào giá mua TB (`gia_bat_thuong` = số lệnh lệch).
- Tóm tắt gọn: nhóm ví dev không nắm token đáng kể -> 1 dòng; ẩn dòng "cách N bước" rỗng; % dễ đọc (0%, <0,01%, 2,50%).
- CSV: `mua_ban_rong`, `chuyen_rong`, `mua_ban_ngay_1..3`, `chuyen_ngay_1..3` (ngày 1 = cũ nhất), `nguoi_gui_lon_nhat`, `nguoi_gui_la`.

## v14 – Mua/bán qua bot/router, ví cùng ký
- Token đi thẳng từ/tới pool (pool đã biết, hoặc ví bên kia có WSOL đổi ngược chiều trong cùng giao dịch) mà SOL của ví không đổi
  = **MUA/BÁN qua bot/router** (Jupiter, bot giao dịch… trả SOL/phí thay). SOL ước tính = WSOL pool nhận/trả (hoặc theo giá pool).
  Cột `mua_qua_router`, `ban_qua_router`, `sol_uoc_tinh_chi`, `sol_uoc_tinh_thu`.
- Ví **cùng ký** giao dịch với holder khác -> `cung_ky_voi_holder` (thường là cùng chủ).
- Sửa tóm tắt hiện "nguồn {}".

## v15 – sửa 20 mục sau rà soát nội bộ

- **Lựa chọn 2 bắt được lệnh mua qua bot/router** (Jupiter, gas relayer, router ký thay): token đi thẳng từ pool vào ví,
  SOL ước tính = WSOL pool nhận. Ghi chú "mua qua bot/router" trong cảnh báo. Logic dùng chung với lựa chọn 3 (`tracer/txutil.py`).
  Quy tắc nhận diện pool chặt hơn: đối tác không ký giao dịch và giá không lệch quá 5 lần giá pool.
- **Một ngưỡng "dịch vụ/bot" dùng chung**: `flag_rules.json` → `"services": {"min_tx_per_day": 2000}` (lựa chọn 1, 2, 3).
  Ví dịch vụ do lựa chọn 3 tự phát hiện được dùng làm nhãn dịch vụ ở cả lựa chọn 1 và 2.
- **cache.db**: chờ khoá 30 giây + WAL, nên chạy 2 cửa sổ cùng lúc không còn lỗi "database is locked".
- **Lựa chọn 3 khi bấm Ctrl+C**: vẫn ghi CSV/TXT/HTML cho phần đã xong, có ghi chú "⚠️ CHƯA ĐỦ". run_log ghi "bị dừng giữa chừng".
- **Lựa chọn 3 → watch.txt**: các ví đáng chú ý (nối ví dev mạnh/vừa đang gom, ví trong nhóm đang gom, ví cùng ký) được thêm vào
  một khối riêng trong watch.txt. Mỗi dòng tự hết hạn sau 7 ngày (`holders.watch_days`; tắt bằng `holders.add_to_watch: false`).
  Các dòng bạn tự thêm và khối cờ đỏ được giữ nguyên.
- Lấy ví cấp tiền từ cache bản đồ khi đã có, nên không tốn request.
- **run_log**: "bỏ qua: CA không hợp lệ" / "bỏ qua: cần RPC (offline)" thay cho "lỗi (mã 2)". Cột so_request có thêm
  "≈N credit" (getProgramAccounts/DAS = 10, enhanced = 100).
- **Windows**: tên thư mục cấm (CON, NUL, COM1…) được thêm hậu tố; console không in được emoji sẽ thay ký tự bằng "?" thay vì dừng chương trình;
  run.bat đặt CA trong ngoặc kép và tự bỏ dấu cách/ngoặc kép thừa.
- HTML holder: `vis-network.min.js` được chép cạnh từng file HTML (dự phòng `../`), nên copy riêng thư mục token vẫn xem được.
- cache.db chỉ giữ 30 lần quét gần nhất mỗi token (`holders.keep_scans`).
- run.sh có menu lặp và lựa chọn 0 để thoát. Dọn mã: bỏ hàm và tham số trùng/không dùng.

## v16 – Trang chủ output/index.html

Mở bằng double-click (không cần mạng, không cần server). Cột trái có 3 mục:
1. **Bản đồ ví từng dev**: tích một hoặc nhiều ví dev. Mỗi ví mở thành 1 tab, và có ô "Lần chạy" để xem lại các bản đồ cũ (lấy từ các file `output/<dev>/YYYYMMDD_HHMM.html`).
   Ví có trong dev_wallets.json nhưng chưa chạy sẽ hiện mờ.
2. **Bản đồ tổng hợp**: mở tong_hop.html như cũ.
3. **Quét holder**: chọn token đã quét và lần quét.

Danh sách được nhúng sẵn trong index.html (file:// không đọc được thư mục). Trang tự tạo lại sau lựa chọn 1 và 3, hoặc bằng mục **4. Mở trang chủ**
trong run.bat / run.sh (`python trace.py --index [--open]`). Cảnh báo (lựa chọn 2) không đổi.

## v17 – trang chủ output/index.html: thêm tổng quan, cảnh báo, so sánh, tìm ví

- **📊 Tổng quan** (mở mặc định):
  - lần chạy gần nhất của lựa chọn 1, 2 và 3: trạng thái ok / dừng / lỗi / bỏ qua, giờ chạy, thời lượng, credit;
  - cảnh báo mới trong 24 giờ, đếm theo mức và theo ví dev;
  - kết luận mới nhất của mỗi token đã quét holder: gom / xả / đứng yên, % nguồn cung, và thay đổi so với lần quét trước.
- **🔔 Cảnh báo**: bảng lấy từ alerts.csv, gồm 30 ngày gần nhất, tối đa 5000 dòng.
  - Lọc theo ví dev, loại tín hiệu, mức, chỉ tín hiệu mạnh, khoảng ngày, và tìm theo chữ.
  - Bấm tiêu đề cột để sắp xếp. Có link Solscan / GMGN.
- **⚖️ So sánh 2 lần chạy**:
  - Bản đồ ví dev: ví mới, ví biến mất, ví đổi cờ.
  - Quét holder của cùng token: ví tăng / giảm nắm giữ, ví mới vào / rời danh sách, ví đổi kết luận.
  - Kết quả được tính sẵn bằng Python cho mọi cặp trong 10 lần mới nhất và mỗi cặp lần liền kề.
- **🔍 Ô tìm ví**: dán địa chỉ ví để xem ví nằm trong bản đồ dev nào, ở tầng mấy, đường đi, nhãn / cờ, các cảnh báo liên quan, và token đang giữ trong lần quét holder mới nhất.
- **Danh sách lịch sử**: hiện 10 lần mới nhất, các lần cũ hơn nằm trong "xem thêm". Không xoá file nào.
- **Dữ liệu**: được chia thành các file JS nhỏ trong `output/_hub/` và chỉ nạp khi cần, nên mở bằng double-click (file://) vẫn chạy.
  - Ô tìm ví chia theo ký tự đầu của địa chỉ.
  - Mỗi cặp so sánh là 1 file riêng.
  - Ảnh chụp gọn của từng lần chạy được lưu trong `output/_hub/snap/`, nên file HTML lớn chỉ phải đọc 1 lần.
- **Tự cập nhật**: trang chủ được tạo lại sau lựa chọn 1, 2, 3, sau khi run_log đã ghi xong, và khi chọn mục 4 "Mở trang chủ".

## v18 – mục 5 "Chạy tất cả"

- Chọn mục 5 trong run.bat / run.sh. Tool hỏi trước:
  - CA token cho lựa chọn 3: nhập 1 hoặc nhiều CA, cách nhau bằng dấu cách hoặc dấu phẩy; bấm Enter để bỏ qua lựa chọn 3;
  - số giờ xét gom/xả (Enter = 72).
- Sau đó tool chạy lần lượt lựa chọn 1 → lựa chọn 2 → lựa chọn 3 cho từng CA, rồi tạo lại và mở trang chủ.
  - Mỗi bước chạy riêng và ghi 1 dòng run_log riêng.
  - Nếu 1 bước lỗi hoặc bạn bấm Ctrl+C trong 1 bước, chỉ bước đó dừng; tool vẫn chạy bước sau.
- Cuối cùng tool in bảng tóm tắt (trạng thái và thời gian từng bước) và ghi thêm 1 dòng run_log `lua_chon = 5`.
- Dòng lệnh tương đương: `python trace.py --all --holders CA1,CA2 --hours 72 --open`.

## v19 – thay đổi chính
- **Giới hạn 12 tầng cho mọi ví** (cả ví đã quét ở lần trước). Đổi trong `flag_rules.json` -> `depth.max_hops`.
- **Chuỗi chuyển thẳng**: ví nhận rồi chuyển ≥ 90% tiền sang đúng 1 ví kế được bám tới cuối (chỉ đi 1 đường, không tính tầng) và hiện thành 1 thẻ "⛓ chuỗi N tầng" trên bản đồ (bấm để xem từng ví). Ví cuối chuỗi coi như tầng 1 và được quét đầy đủ. Ví giữa chuỗi chuyển thêm ra ngoài đáng kể thì không thu gọn.
- Cạnh 0 SOL vẽ nét đứt màu xám. Số ví theo tầng khớp đúng số ví trên bản đồ.
- **Cảnh báo**: ví dev + ví vừa có cảnh báo (3 ngày) kiểm tra mọi lần; ví khác xoay vòng, nhớ chỗ dừng. Giới hạn 30 phút (`alerts.alert_time_budget_min` hoặc `--alert-budget`). Bỏ ví bắn tỉa đã im 7 ngày. Độ phủ ghi vào `output/alert_coverage.csv`.
- **Lý do theo dõi**: `output/watch_list.csv` và cột `ly_do_theo_doi` trong `flags_current.csv`; hiện trong trang chủ (Cảnh báo, Tìm ví).
- **Mục 5**: chạy 1 (bản đồ) -> 3 (holder) -> 2 (cảnh báo) -> trang chủ.
- **Quét holder**: lưu cố định top 100 và % nguồn cung của từng lần quét; biểu đồ lịch sử dùng số đã lưu.
- **Dev tạo token hàng loạt**: dev tạo hơn 5 token trong 24 giờ hiện ở đầu trang chủ (`alerts.serial_launch_min_tokens`, `serial_launch_window_h`).
- **Gộp cảnh báo theo token**: `output/alerts_theo_token.csv` + bảng trong trang chủ (alerts.csv giữ nguyên). Cảnh báo không nối ví dev được ẩn mặc định trong bảng và không tự kéo ví vào danh sách theo dõi (`alerts.watch_unlinked_alert_wallets`).

## v20 – thay đổi chính

**Sửa theo góp ý v19.1c**
- Thử lại RPC được ghi theo mã lỗi (429, 5xx…) và theo phương thức. Gặp 429 thì tự giảm tốc ~25% (thấp nhất 2 yêu cầu/giây), sau 30 giây ổn định thì tăng lại dần. Lô getTransaction tự giảm 10 → 5 khi bị 429. Cấu hình ở `rpc` trong flag_rules.json.
- alert_coverage.csv và run_log.csv có thêm cột `con_tro_uu_tien`, `con_tro_xoay_vong`, `xoay_vong_tu_vi_tri`, `credit_uoc_tinh`, `thu_lai_chi_tiet`, `quy_credit`.
- hub_review.csv mặc định bỏ ví nằm sau ví dịch vụ, mỗi địa chỉ chỉ một dòng, tầng thấp xếp trước (`services.hub_review_include_behind`, `services.hub_review_max_hop`).
- Ví có cảnh báo ĐỎ trong 3 ngày gần nhất vẫn được giữ trong danh sách theo dõi, kể cả khi nằm sau ví dịch vụ (`alerts.keep_red_behind_service`, `alerts.keep_red_behind_service_days`).

**Mới**
- Quỹ credit cho mỗi lần chạy (`budget.run_total_credit` = 70000, `budget.map_credit` = 50000, `holders.credit_budget` = 3000, `alerts.credit_budget` = 12000 – mức của v20.2). Khi hết quỹ, chương trình dừng gọn, lưu bản đồ, mã thoát 5, lần sau chạy tiếp.
- Dev nào có nhiều cảnh báo gần đây (3 ngày) thì được chia nhiều thời gian/credit hơn (`map.priority_by_activity`, `map.min_share`, `map.max_share`).
- Dùng chung dữ liệu giao dịch trong một lần chạy: data/run_cache.db (`run_cache.*`), nên các bước sau không tải lại giao dịch bước trước đã tải.
- Tải trước song song nhưng vẫn giữ giới hạn tốc độ (`map.prefetch`, `alerts.parallel_wallets`).
- Trang `output/ho_so_dev.html` (Hồ sơ dev) và `output/so_sanh_nhieu_dong.html` (So sánh nhiều đồng) có nút trên trang chủ. run.bat mục 6 = So sánh nhiều đồng.

**Sửa theo rà soát**
- Mục sàn (CEX): tính theo từng giao dịch thật với ví sàn, ghi rõ chiều (rút từ sàn → ví / ví → nạp vào sàn), số SOL và tầng. Ví "nạp sàn (nghi)" không còn được tính là sàn thật, không cộng trùng. Tính lại sau khi gộp bản đồ cũ (data.json v19 cũ cũng được tính lại). Tầng lấy theo tầng đã tính lại của bản đồ.
- Cảnh báo: giao dịch tải lỗi không còn bị đánh dấu "đã xem"; con trỏ giữ nguyên để lần sau tải lại.
- Gộp bản đồ cũ: tính lại SOL vào/ra, sàn, tầng. Ví cũ quá `map.prev_keep_runs` (5) lần không còn thấy thì bỏ, và in ra % ví cũ.
- Ví cấp tiền đầu tiên: lật nhiều trang (tối đa `holders.funder_max_pages` = 5) để tìm giao dịch cũ nhất. Nếu không chắc chắn thì ghi "chưa chắc".
- data.json và watch.txt được ghi an toàn (ghi file tạm rồi thay thế), nên tắt máy giữa chừng không làm hỏng file.
- Nếu muốn vẽ lại bản đồ từ đầu, không gộp bản đồ cũ: `python trace.py ... --fresh-map`.

Lưu ý: dữ liệu chỉ để tham khảo, không phải lời khuyên mua/bán. KHÔNG gửi file .env, cache.db, run_cache.db cho người khác.

## v20.1 – sửa theo rà soát nội bộ

**Tốc độ & credit (gói Helius FREE)**
- Gói Helius FREE chỉ cho **10 req/s**. Tốc độ mặc định là 8 req/s. Có **trần cứng 10** (`rpc.max_rps`): đặt `RPC_RPS` trong .env hoặc `--rps` cao hơn thì vẫn chỉ chạy 10. Công cụ không dùng `getTransactionsForAddress` (chỉ có ở gói trả phí).
- Credit ước tính của từng method nằm trong `credit_weights` (flag_rules.json). Mặc định 1 cho getSignaturesForAddress/getTransaction và 100 cho enhanced. **Hãy xem bảng điều khiển Helius (Usage) sau một lần chạy.** Có tài liệu Helius ghi 10 credit cho 2 method này. Nếu số credit thật ≈ 10 lần cột `credit_uoc_tinh` thì đổi 2 dòng đó thành 10, để quỹ credit tính đúng.
- Helius báo "max usage reached" tạm thời thì công cụ giảm nửa tốc độ, rồi **tự tăng lại** khi ổn (trước đây bị chậm luôn tới hết lượt). Chỉ các câu báo hết hạn mức thật mới bị coi là hết credit. Chữ "credits" hay "upgrade" chung chung không còn bị hiểu nhầm.
- Retry-After dạng ngày giờ cũng được hiểu. Lô getTransaction bị hạ vì 429 thì sau 120 giây ổn định được trả lại như cũ (`rpc.batch_restore_after_s`).

**Quỹ credit**
- Mỗi ví dev có quỹ mềm = phần quỹ bản đồ còn lại × phần chia của ví dev (`budget.per_dev_credit`). Ví dev đầu không còn ăn hết quỹ của các ví sau. Phần dùng không hết được chuyển cho ví sau. Còn dư thì lượt sau chạy tiếp cho ví dev còn dở.
- Số credit đã dùng được ghi dồn vào file quỹ khoảng mỗi 300 credit (`budget.sync_every_credit`, ghi an toàn). Tắt ngang cửa sổ thì quỹ không bị đếm hụt nhiều.
- File quỹ có tên riêng cho mỗi lượt chạy (`data/run_budget_<giờ>_<pid>.json`), nên 2 cửa sổ chạy cùng lúc không ghi đè nhau. File bỏ lại quá 2 ngày tự được dọn.

**Khác**
- Luật "nạp vào sàn" chỉ tính ví sàn thật. Ví "NẠP SÀN (nghi)" không còn bị coi là sàn.
- Tải trước song song: ví không còn trong hàng đợi thì bỏ. Ctrl+C thì các luồng phụ dừng ở trang/lô kế tiếp, không tiêu thêm credit.
- Mục sàn ghi rõ "qua ví DỊCH VỤ nghi (liên kết yếu)" khi đối tác là ví dịch vụ.
- Ví cấp tiền "chưa chắc" được tra lại sau 7 ngày (`holders.funder_recheck_days`) và không dùng để gom cụm (`holders.cluster_unsure_funder`).
- Các file html, hub, holder và watch.txt đều được ghi an toàn. watch.txt giữ kiểu xuống dòng của Windows như trước.

**Lưu ý về data/run_cache.db (kho giao dịch dùng chung)**
- Kho chỉ giữ giao dịch **72 giờ gần đây** (`run_cache.keep_hours`). Mỗi mục bị xoá sau 12 giờ (`run_cache.ttl_hours`). Giao dịch cũ hơn 72 giờ không được lưu vào kho, nên kho giúp chủ yếu cho các bước trong cùng lượt chạy và ví mới hoạt động. Với ví cũ thì gần như không giúp gì (ví cũ vẫn dùng bộ nhớ chính cache.db).
- Kho chỉ được dọn lúc bắt đầu mỗi bước. Có thể xoá file này bất cứ lúc nào khi không chạy, và không gửi file này cho người khác.

## v20.2 – sửa chạy chậm ở lượt chạy đầu tiên của v20 (gói Helius FREE)

- **Nguyên nhân:** v20 cứ gặp một lần 429 là giảm 25% tốc độ, xuống tới 2 req/s, và mỗi 30 giây chỉ tăng lại 10%. Chỉ vài lần 429 lẻ tẻ cũng làm cả lượt chạy chậm (log: "tự giảm tốc nhiều lần, thấp nhất 2 req/s").
- **Bây giờ:**
  - 429 lẻ tẻ không làm giảm tốc. Chỉ khi có ≥ 8 lần 429 trong 10 giây (`rpc.slow_after_429s`, `rpc.slow_window_s`) mới giảm ~25%, và không dưới **4 req/s** (`rpc.min_rps`).
  - Cứ 15 giây không có 429 thì tăng lại **+1 req/s** (`rpc.ramp_up_after_s`, `rpc.ramp_up_step_rps`), về 8 req/s trong khoảng 1 phút.
- **Quỹ credit mặc định được nâng lên.** Ví dụ minh hoạ (không phải số liệu đo được): một bản đồ có thể dùng vài chục nghìn credit, vì mỗi lần Helius Enhanced tốn **100 credit** (theo bảng giá Helius); bước cảnh báo và quét holder tốn ít hơn nhiều.
  - Quỹ mới: `budget.map_credit` = 50.000, `budget.run_total_credit` = 70.000, `alerts.credit_budget` = 12.000. Lượt bình thường không còn bị dừng sớm.
  - Gói FREE có 1.000.000 credit/tháng. Số lượt mỗi tháng tuỳ kích thước bản đồ; xem dòng credit tháng mà công cụ in ra.
- **Lưu ý khi so sánh:** số "request" của v20 không so trực tiếp với v19.1c được. v20 gửi getTransaction theo lô (5–10 giao dịch / 1 request). Hãy so bằng **credit** (≈ số giao dịch tải được).
- Tải trước song song chỉ chạy khi còn luồng rảnh (không xếp hàng). run_log ghi "tải trước X ví (dùng Y, bỏ Z)" để đo hiệu quả. Kho run_cache.db không fsync mỗi lần ghi nữa.

## v20.3 (sửa sau khi chạy thử v20.2)
Xem lịch sử phát hành. Tóm tắt: bước cảnh báo chạy ví dev → ví vừa cảnh báo → xoay vòng (xoay vòng giữ tối đa 30%);
gộp ví dev cùng mạng lưới (EXAMPLE_B + EXAMPLE_C) thành 1 nhóm (cảnh báo/thời gian/cờ ví chung đếm 1 lần); bỏ cảnh báo trùng;
bot bắn tỉa (cụm chia tiền mua hàng loạt token) → 1 dòng thông tin, không vào danh sách theo dõi; tải trước tắt mặc định;
Enhanced chỉ dùng khi đáng (phần chữ ký chưa cache) và ghi credit riêng; credit theo ví dev trong run_log;
log UTF-8 tự ghi trong `logs/`; giữ máy không ngủ khi chạy (Windows). Chạy tự động bằng Task Scheduler: dùng `run_task.bat`.

## v20.4 (theo review v20.3)
Xem lịch sử phát hành. Tóm tắt: mốc 70% ví ưu tiên tính sau bước ví dev; luật bot bắn tỉa chặt hơn (mua sớm + lặp cùng số SOL, bỏ token không rõ người tạo, nhãn hết hạn 14 ngày, miễn trừ ghim tay/watch.txt/`split_bot_exempt`, bot chỉ xoay vòng); lọc trước bằng Helius **Parsed Events** (10 credit/100 chữ ký, thay Enhanced 100 credit; tự quay về Enhanced nếu lỗi); tải thẳng có trần 500 chữ ký và dừng sau 1 khúc; khoá cảnh báo không phụ thuộc thứ tự ví.

## v20.5 (theo review v20.4)
Xem lịch sử phát hành. Tóm tắt: nhãn bot hết hạn thật (14 ngày kể từ lệnh mua mới nhất); đếm lệnh mua/bán pump.fun chưa gắn swap trong Parsed Events (`map.pump_as_swap` để bỏ qua, mặc định tắt); lỗi tạm khi lọc trước → hoãn tới lượt sau thay vì tải thẳng; 429 không tính credit; bỏ qua giao dịch thất bại; ví gửi bot giữ lý do theo dõi cũ.

## v20.6 (theo review v20.5)
Xem lịch sử phát hành. Tóm tắt: nhãn bot hết hạn không còn làm cảnh báo cũ của bot hiện lại thành cảnh báo ĐỎ mới (bảng `bot_summarized` + bỏ cụm cũ hơn 14 ngày); `map.pump_as_swap` bật/tắt có tác dụng ngay (áp dụng lúc đọc); lọc trước lỗi `map.prefilter_fail_runs` (3) lượt liên tiếp → cảnh báo ⚠ trong tóm tắt + cột `canh_bao_loc_truoc` của run_log và tải thẳng có trần.

> Lưu ý (theo thiết kế): ví **cờ red** kiêm **bot bắn tỉa** vẫn được theo dõi (lý do "cờ red + nghi bot bắn tỉa…") nhưng chỉ xoay vòng, **không vào nhóm ưu tiên** cho tới khi nhãn bot hết hạn (14 ngày sau lệnh mua cuối). Muốn ví đó luôn được ưu tiên: thêm vào `alerts.split_bot_exempt`, ghim tay trong flags.csv hoặc watch.txt.

## v20.6.1 (vá nhanh)
Xem lịch sử phát hành: cụm chia tiền thật trên token mà bot đã mua lại được cảnh báo (khoá bot theo cả ví gửi); cửa sổ 14 ngày chỉ áp cho cụm / ví liên quan bot; nâng cấp cache.db chịu được 2 tiến trình cùng lúc.

## v20.6.2 (vá khẩn bản đồ bị co)
Xem lịch sử phát hành. Lượt 2 "dùng thời gian dư" / lượt chưa quét hết không còn xoá ví cũ khỏi bản đồ (tuổi ví cũ đếm theo lần chạy, chỉ bỏ ví cũ ở lượt chính đã quét hết). Khôi phục ví đã mất từ bản sao lưu: `python tools/restore_maps.py --backup <thư mục sao lưu> --current output` (chỉ xem), thêm `--apply` để ghi.

## v20.7 (bản đồ không còn mất ví · máy tạo coin · 429)
Xem lịch sử phát hành. Tuổi ví cũ tăng tối đa 1 lần mỗi lần chạy, và chỉ khi ví nối với nó đã được mở rộng lại. Không bao giờ bỏ ví cờ đỏ/cam, ví thuộc cụm chia tiền, ví trong watch_list hay ví có cảnh báo. Ví bị bỏ được ghi vào `data_pruned.json`. Máy tạo coin nội bộ (vd. FakeBot → FakeCr) được gộp thành 1 dòng 🏭 mỗi lượt; ví tạo token được gợi ý trong `output/goi_y_vi_dev.csv` (không tự thêm). Gói Free: lô getTransaction 5, giảm tốc sau 3 lần 429, trần 8 req/s, và giảm tốc khi tỉ lệ 429 vượt 10% trong 60 giây.
v20.7.1: `--source` nhận cả file HTML bản đồ cũ (bản đồ nhúng); khôi phục không đánh dấu sai ví hiện tại là ví cũ.
Khôi phục bản đồ (Windows, trong `D:\dev-tracer`, khi công cụ đã dừng):
`.venv\Scripts\python tools\restore_maps.py --current output --dry-run --source <data.json 1> --source <data.json 2> …`. Xem kết quả xong, chạy lại y hệt nhưng đổi `--dry-run` thành `--apply` để ghi.
