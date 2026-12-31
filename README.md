# LinkedIn B2B Prospecting Agent (Google Sheets + GitHub Actions)

Hệ thống tự động tìm kiếm, phân tích prospect LinkedIn (thị trường US/AU/CA) và soạn tin nhắn follow-up sau khi kết nối được chấp nhận. Toàn bộ dữ liệu đọc/ghi trực tiếp lên **Google Sheets** — người dùng cuối chỉ cần 1 đường link Sheet, không cần cài đặt phần mềm.

## Cấu trúc thư mục

```text
.
├── .github/workflows/
│   └── prospect.yml       # Cron chạy ngầm (discover 06:30 UTC+7, followup mỗi 2 tiếng) + trigger tay
├── apps_script/
│   └── Code.gs            # Menu nút bấm trong Google Sheets gọi GitHub Actions
├── src/
│   ├── main.py            # CLI: python src/main.py --mode init-sheet|discover|followup
│   ├── config.py          # Đọc biến môi trường / .env
│   ├── search.py          # Tavily / Serper.dev X-ray search + chuẩn hóa URL + Jina Reader
│   ├── analyzer.py        # Gemini API (google-genai) + structured output + retry 429
│   ├── sheets.py          # Đọc/ghi Google Sheets (Leads, Config, Blacklist)
│   ├── schemas.py         # Pydantic schemas (ProspectReport, FollowUpDraft)
│   └── prompts.py         # System prompts & user prompt builders
├── tests/                 # Unit & integration tests (mocked)
├── requirements.txt
└── .env.example
```

## 1. Tạo Google Service Account & chia sẻ Google Sheet

1. Vào Google Cloud Console → tạo hoặc chọn 1 project.
2. Bật **Google Sheets API** (và Google Drive API nếu cần).
3. Vào **IAM & Admin → Service Accounts → Create Service Account**.
4. Tạo key JSON (`Keys → Add Key → Create new key → JSON`) và lưu file an toàn ngoài Git (không commit).
5. Tạo 1 Google Sheet mới, copy `SHEET_ID` từ URL (`https://docs.google.com/spreadsheets/d/<SHEET_ID>/edit`).
6. Nhấn **Share** trên Google Sheet và cấp quyền **Editor** cho email của Service Account (`...@...iam.gserviceaccount.com`) và email người sử dụng.

## 2. Chạy thử local

```bash
uv venv .venv
uv pip install --python .venv/bin/python -r requirements.txt
cp .env.example .env
```

Điền 4 biến bắt buộc trong `.env`:
- `GEMINI_API_KEY`
- `TAVILY_API_KEY` *(khuyên dùng, lấy tại https://app.tavily.com — hoặc dùng `SERPER_API_KEY` làm fallback)*
- `GOOGLE_SA_JSON` (đường dẫn tới file `.json` local, chuỗi JSON thô, hoặc chuỗi base64 của JSON)
- `SHEET_ID`

Khởi tạo 5 tab (`Hướng dẫn`, `Leads`, `Config`, `Blacklist`, `Logs`), tự ẩn cột `Lead ID`, thu gọn nhóm báo cáo sâu `L:U` (gồm cột `T: 9. Suggested LinkedIn Message`, bấm `+` trên cột `V` để mở), freeze cột `A:E`, dropdown `Status`/`Market`/`Type`, tooltip hướng dẫn, conditional formatting & KPI tự động trên `Hướng dẫn`:

```bash
.venv/bin/python src/main.py --mode init-sheet
```

Nâng cấp tab `Config` lên `DAILY_LIMIT=100` và bổ sung các `QUERY` mẫu còn thiếu (không xóa dữ liệu cũ):

```bash
.venv/bin/python src/main.py --mode sync-config
```

Bổ sung tin nhắn đề xuất ở cột `T` (`9. Suggested LinkedIn Message`) cho các dòng cũ chưa có dữ liệu (dựa trên cột `S`, không cần search API key):

```bash
.venv/bin/python src/main.py --mode backfill-messages
```

Sửa lại định dạng LinkedIn URL (cột `F` và cột `U`) cho các dòng cũ bị lowercase percent-encoding (không tốn API credit):

```bash
.venv/bin/python src/main.py --mode fix-urls
```

Chạy test discovery 5 lead đầu:

```bash
.venv/bin/python src/main.py --mode discover --limit 5
```

Chạy test dry-run (không ghi vào Sheet):

```bash
.venv/bin/python src/main.py --mode discover --limit 2 --dry-run
```

Đổi `Status` của 1 dòng trong Sheet sang `Accepted`, rồi chạy follow-up:

```bash
.venv/bin/python src/main.py --mode followup
```

Chạy unit tests:

```bash
.venv/bin/pytest -v
```

## 3. Gắn Apps Script vào Google Sheets

1. Mở Google Sheet → **Extensions → Apps Script**.
2. Dán nội dung [apps_script/Code.gs](apps_script/Code.gs) vào `Code.gs` và nhấn **Save**.
3. Vào **Project Settings → Script Properties** và thêm 3 biến:
   - `GITHUB_TOKEN`: Fine-grained Personal Access Token chỉ cấp quyền **Actions: Read and write** cho đúng private repo.
   - `GITHUB_OWNER`: GitHub username hoặc org name.
   - `GITHUB_REPO`: Tên repository.
4. Reload Google Sheet để thấy menu **🤖 WGT LinkedIn**.
5. Lần đầu người dùng bấm nút trên menu, Google sẽ yêu cầu cấp quyền 1 lần duy nhất (`Continue → Allow`).

## 4. Triển khai GitHub Actions (Private Repo)

1. Push code lên **private repository** trên GitHub.
2. Vào **Settings → Secrets and variables → Actions → New repository secret**, thêm:
   - `GEMINI_API_KEY`
   - `TAVILY_API_KEY` *(khuyên dùng — hoặc `SERPER_API_KEY` nếu muốn dùng Serper làm fallback)*
   - `GOOGLE_SA_JSON` (dán nguyên nội dung JSON hoặc chuỗi base64)
   - `SHEET_ID`
   - *(Tùy chọn)* `JINA_API_KEY` (nếu vượt free tier Jina Reader)
3. Kiểm tra tab **Actions → Prospecting Agent → Run workflow** để chạy thử `discover` hoặc `followup`.

Lịch chạy tự động trong `.github/workflows/prospect.yml` (tối ưu cho 100 lead/ngày):
- `discover` đợt 1 (50 lead): `30 23 * * *` UTC (06:30 sáng giờ Việt Nam, UTC+7)
- `discover` đợt 2 (50 lead): `30 6 * * *` UTC (13:30 chiều giờ Việt Nam, UTC+7)
- `followup`: `0 */2 * * *` (mỗi 2 tiếng tự động xử lý các dòng `Status = Accepted` chưa có tin nhắn ở cột `J`)

Tùy chọn tăng tốc / tiết kiệm credit (đặt trong `.env` hoặc GitHub Actions Variables):
- `ENRICH_WORKERS=4`: số luồng enrich song song (1–8)
- `SHEETS_BATCH_SIZE=10`: số dòng gom lại ghi 1 lần lên Google Sheets
- `TAVILY_COMPACT_ENRICH=true`: gộp tìm website + tin tức vào 1 lần gọi Tavily/lead (giảm ~50% credit)
- `GEMINI_REQUEST_DELAY_SEC=0.5`: độ trễ giữa các lần gọi Gemini
