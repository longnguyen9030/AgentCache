# AgentMonitor

Dashboard chạy local để đo hiệu quả **context** và **prompt caching** của Claude Code và Codex. Chỉ cần Python 3.11+ (stdlib), không phải cài thêm gói nào.

## Chạy

```powershell
cd D:\EdgeSaaS\CacheMeasure
python -m agentmonitor serve --open
```

Mở http://127.0.0.1:8765. Server chỉ bind localhost và tự quét log tăng dần mỗi 30 giây.

| Lệnh | Việc |
|---|---|
| `python -m agentmonitor scan` | Quét tăng dần (chỉ đọc phần log mới) |
| `python -m agentmonitor rebuild` | Xóa dữ liệu thống kê rồi đọc lại toàn bộ log (log gốc không bị đụng tới) |
| `python -m agentmonitor check-pricing` | Liệt kê model trong log chưa có giá |
| `python -m agentmonitor reconcile` | Đối chiếu tổng per-request với bộ đếm cộng dồn của agent |
| `python -m agentmonitor privacy-check` | Lấy ngẫu nhiên text từ log, kiểm tra không có đoạn nào nằm trong DB |
| `python -m unittest discover -s tests -t .` | Chạy test |

## Nguyên tắc dữ liệu
- **Chỉ đọc log:** mở bằng `rb`. Lưu offset và hash 4 KB đầu của từng file. File bị ghi lại hoặc cắt ngắn sẽ được đọc lại từ đầu; nhờ upsert idempotent nên số liệu không tăng.
- **Không tính trùng:**
  - Claude: dedupe theo `message.id` (một response bị ghi thành nhiều dòng stream).
  - Codex: dùng `token_usage_record` theo `response_id`. `total_token_usage`, `thread_token_usage` và `cost-state` là số cộng dồn, chỉ lưu dạng snapshot để đối chiếu.
- **Chuẩn hóa:** `prompt_tokens` = toàn bộ context gửi lên.
  - Claude: `input_tokens` **không** gồm cache, nên prompt = input + cache read + cache write.
  - Codex: `input_tokens` **đã gồm** cached, nên uncached = input − cached − write.
- **Thiếu dữ liệu thì hiện N/A**, không điền 0, không ước lượng. Dấu `*` nghĩa là chỉ một phần request có dữ liệu.
- **Quyền riêng tư:** DB chỉ chứa số, tên model/tool, đường dẫn cwd, timestamp, session id và HMAC của tham số tool (khóa nằm trong `config.json`). Không lưu prompt, code, output hay asset.

## Giá (`pricing.json`)
Giá lấy từ tài liệu chính thức; mỗi model ghi kèm `source_url` và `verified_at`. Chi phí được tính lúc xem, nên khi cập nhật giá thì dữ liệu cũ cũng tính lại theo giá mới. Để cập nhật, nhờ Claude: *"cập nhật pricing.json theo tài liệu chính thức"*.
- Codex chạy trên gói thuê bao, nên cost là **giá API tương đương**.
- Log Codex không ghi TTL của cache write, nên cost cache write là N/A khi số token này > 0 (hiện tại luôn bằng 0).

## Mở rộng
- **Thêm nguồn log mới:** viết một file `agentmonitor/ingest/<tên>.py` có subclass `Parser` rồi gọi `register()`, sau đó import nó trong `reader.py`.
- **Thêm measurement:** thêm vào `metrics.measure()` và mảng `SPEC` trong `web/app.js`.
- **Thêm detector:** viết thêm hàm trong `detectors.py`; ngưỡng đặt trong `config.json`.

## License
MIT, xem [LICENSE](LICENSE).
