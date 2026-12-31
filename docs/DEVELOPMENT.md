# 開發、驗證與發布

[專案首頁](../README.md) · [進階工具接入](ADVANCED_TOOLS.md) · [測試](#測試與瀏覽器驗收) · [效能](#效能驗收) · [發布](#建置ci-與發布) · [版本紀錄](../CHANGELOG.md)

## 環境與目錄

使用 Windows x64、Python 3.11、Git 與 Node.js 24。在專案根目錄執行下列指令。已安裝固定依賴時可直接使用既有的 Windows Python 環境。

```powershell
py -3.11 -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements-build.lock.txt
.venv/Scripts/python.exe run.py --data-dir ./VGHKS-bot-data
```

`pyproject.toml` 和 `requirements-build.lock.txt` 固定 SDK、刀表共用核心與 biometry-parser 的完整 Git commit。以 `tools/verify_repository.py` 核對安裝來源，同版號不同 commit 仍需重新安裝。搬移工作區後若啟動腳本仍指向舊位置，改用 Python 執行 `-m pip` 等模組或重建虛擬環境。

| 位置 | 用途 |
| --- | --- |
| `vghks_bot/`、`vghks_bot/static/` | 正式後端與主畫面、內嵌工具和離線檢閱介面 |
| `tests/`、`tools/`、`.github/` | 合成案例、契約、建置、量測及 CI |
| `.build/`、`dist/` | 暫存與驗證報告、當前可執行檔及發布產物。清理前確認仍需的 checkout 和備份 |
| `output/`、`.playwright-cli/`、`.local/` | 本機截圖、日誌、私人診斷與封存，勿提交 |
| `VGHKS-bot-data/` 或外部資料庫 | 含帳密、解密材料、病歷、附件及工作進度，禁止當成快取清除或納入發布 |

標準版從 PDF 文字層擷取量測。OCR 版另含 RapidOCR、ONNX Runtime 與 PP-OCRv6 small，打包時依模型清單驗證 SHA-256。原始碼環境可執行 `python run.py --install-biometry-models` 準備模型，預設為 `~/.cache/biometry_parser/models`，可用 `BIOMETRY_PARSER_MODEL_CACHE` 改位置。

## 架構與不變條件

```text
本機瀏覽器 → BotServer → DatabaseManager → BotApplication
  ├─ 全程式共用 NetworkGate
  └─ 每帳號 Workspace
       ├─ Review、Analysis、RetinaWorkbench、Approvals 等工具
       ├─ ClinicalResources、OrderIndexes → 帳號 SQLite 與附件
       ├─ AccountGateway → NetworkGate → SDK → 院內
       ├─ 本機辨識、人工核對、效能統計、診斷
       └─ SheetService → Google Sheets
```

[進階工具指南](ADVANCED_TOOLS.md)負責入口、資源選擇、任務與 UI 接入。此處列出修改底層時必須保留的行為。下列程式路徑相對於 `vghks_bot/`。

### 身分與儲存

- `bot_server.py` 保留本機 Host、Origin、Session、CSRF、工作區權限與資料庫切換租約。延遲回應、快取及進行中的讀取都要隔離帳號、資料庫、病人、完整就診識別和查詢條件。切換來源後不採用舊結果。來源文字只當文字呈現，不執行回傳 HTML。
- `clinical_identity.py` 核對身分，`encoding.py` 處理解碼。`library.py`、`bot_store.py`、`migrations.py` 保留版本、任務引用和可重建摘要。SQLite 以 WAL 快照及批次交易保持一致。成功回應在帳號序列鎖內使用遞增時間戳，避免同秒或時鐘回退覆蓋新版。
- `databases.py` 建立備份與唯讀副本時保持來源不變。新增表或附件要驗證舊資料、備份、還原、唯讀、登出、撤銷及清除。清除先預覽，再核對引用，保留集合、手動 TAG、備註與診斷。不可讓舊任務回寫已刪內容。
- 病歷檢閱按需讀取 40 位摘要及當前病人 SOAP，依實測高度維持捲動位置。虛擬列及本機預讀不可順帶向院內取得全員基本資料、歷年數值或醫囑。

### 帳號與院內請求

| 控制層 | 實作要點 |
| --- | --- |
| `tool_policy.CATALOG` | 單一登錄表產生 `TOOLS`、`OWNER`、`FAMILIES`。由帳號範圍的 `/api/tools/focus` 接收頁面、暫時視窗識別與序號。前端每 15 秒續期，45 秒失效，失焦或換帳號撤回。焦點訊息不含病人資料。 |
| `task_manager.AccountQueue` | 只允許不同家族且可安全交錯的讀取批次依焦點啟動。同一寫入目標、未登錄操作、刀表寫入與重新分類保持獨占。普通批次被插隊三次後保留順位。 |
| `bot_gateway.AccountGateway`、`request_scheduler.NetworkGate` | 先取得共用名額再鎖帳號，同帳號 SDK 操作序列化。共用讀取繼承仍在等候的前景訂閱者，取消最後一位時降回原優先權。背景請求或共用讀取被超越五次後提升層級，即時互動仍優先。 |
| `scanner.request_policy`、`ClinicalTransport` | 單調時鐘控制全程式發送間距，保留 SDK 隨機等待、取消、登入恢復、429／503 退避及 `Retry-After`。僅在已核對 PRQ 報告範圍內的指定影像或 PDF GET 使用快速附件規則，仍逐一下載。 |
| 獨立調閱連線 | 依 `retina_download/portal.py` 綁定 `gateway.gate.bind(..., background=True)`，逐次傳輸取得名額。調閱確認、SDK 等待及重試退避期間釋放背景名額。各連線保留各自的 Cookie 與 PRQ 病人狀態。 |

### 共用資料與增量更新

- 可重用入口見[資料共用表](ADVANCED_TOOLS.md#資料共用)。`library.encounter_cache` 以實際就診日判斷 SOAP 和單次數值，當日 60 秒，完整歷史內容持續共用。`current_cache` 用於掛號與到診核對，看診當日取得的名單隔日需再確認。時效與合併等待以 `tool_policy.CACHE` 為準。
- 同一工作階段、資料版本、病人和資源的不同連線只等候發布後再各自核對快取。前景最多等 0.2 秒，背景最多 1.5 秒。超時、指定強制更新或驗證未過時仍可能各自發送請求。
- 登出時暫停白內障與青光眼的背景佇列，各最多等 1 秒讓目前讀取存檔。若登入階段先失效，捨棄尚未保存的回應，病人保留在待辦清單。重新登入並按繼續後，只補查未完成的資料。
- `OrderIndexes.current` 合併單次、歷年和近期狀態。用 `steps_for` 批次讀取，`report_cache.py` 核對版本。附件核對格式、歸屬及完整性後原子保存並逐份發布。部分解析、失敗和缺檔均不算完整，`retina_reports.py` 只在取得完整清單後撤下舊圖。
- `RetinaQueue` 每帳號一條下載序列。開啟及繼續時檢查全批，選取時只查該人，進度不當授權。以 `tool_policy.checked_today` 和 `ORDER_SCOPE` 判斷同日完成的涵蓋範圍。從已授權清單成員對照 `intake_rows` 與 `subjects`，重開程式也能跨清單重用。IVI 與青光眼的部分結果只沿用 60 秒以避免立即重排。命令 `today` 從最近眼科就診補查後續執行資料，不建立歷史完成標記。首圖即時發布，其餘約 1.5 秒整併一次，這個間隔只控制本機發布。
- `Batch.snapshot` 與 SQLite 逐列更新。`ivi_sources`、`ivi_evidence` 分別記錄來源解析和各日期依據。只改影像時沿用既有事件，展開時才載入原文。`image_revision` 核對個別影像，事審版本獨立。
- `ReviewLookups` 只把當天無額外篩選的病歷號查詢視為完整。離線用 `local_preview`。需補查時同批共用 `ReadinessToken`，空檔執行 `retina_review_idle`，`reviews` 提升目標順位，`reviews_status` 只讀進度。經 `remember_patient_result` 回存，不啟動追蹤。遇 `should_pause` 停止後續請求。

### 辨識與 PACS

- `image_analysis.py` 以內容、版本和範圍識別處理結果。白內障掃描擷取另核對來源索引、PDF 雜湊、指定頁及類別。預覽與辨識共用下載。人工草稿以病人、附件、雜湊保存，寫入核驗擷取代碼與修訂版本，清除相依資料時同步清除。Biometry-Clip 批次 schema 1 保留原始解析依據。
- 青光眼與 IVI 的自動辨識由 `glaucoma_worker.py`、`retina_capture.py` 在帳號內排程。外框用 `/status?capture=1` 取得 `capture_status.py` 彙整的計數與五分鐘內最多 32 筆通知，無須讀取影像或重新啟動工作。`capture-progress.js` 依資料庫、取樣順序及通知代碼忽略失效或重複的回應。以 `tests/bot_glaucoma_entry.py` 暫停合成辨識，離開工具後才放行，驗證進度、完成提示與返回後的結果。
- 白內障複製與下載 JSON 時，依核對視窗綁定的病人填入 `documents[].data.patient_id`。若原始值不同或缺漏，以字串寫入 `candidate_value`，`value` 留空，保留 `unverified` 與原始 `parsed_data`。不得把主程式帶入的值標記為解析器已交叉驗證。相同的辨識結果保留原驗證狀態。
- PDFium 在程序內序列執行，背景擷取占用期間由短生命週期的獨立程序查頁數。白內障開啟擷取視窗才查頁數，計時從排入背景作業起算。驗收時用 `tests/bot_biometry_entry.py` 核對單份與批次選頁、關閉再開的進度、來源定位及病歷號不符提示。IVI 地端模型接口見[研究模型](RETINA_ANALYSIS.md#接地端研究模型)。
- `pacs.py` 只接受已核對清單的指定醫囑。明確 POST 至 `/reviews/pacs/open` 後，先唯讀預檢 DownloadApp，沿用帳號 SDK 序列鎖查原生參照。舊資料只補明細或文字，不重抓 JPG。不可將 JPEG 參照轉作原生參照，有多份時由使用者選擇。
- 本機交接使用獨立 Session、跨程序鎖及全帳號互斥。不可快取啟動 context、回傳 Study／IP／URL、自動重送或代為啟動安裝 EXE。`HANDOFF_SENT` 只證明交接已送出。

## 測試與瀏覽器驗收

從專案根目錄執行下列命令。自動測試使用合成資料、一次性金鑰及暫存資料庫。

**本機臨床測試資料**　經授權的檔案集中放在 Git 儲存庫外的 `clinical-test-data/`。檔案、畫面及明細不得提交或封裝。實測只記錄筆數、耗時和快取命中情況。

- `Cataract/` 保存白內障 PDF 的獨立副本。直接複製檔案，避免使用硬連結。
- `IVI/`、`Glaucoma/` 分別保存原始下載 ZIP。
- 更換 PDF 或 ZIP 後，更新 `clinical-test-data/SHA256SUMS.txt`。

```powershell
# 首次準備固定版本 actionlint，驗證 SHA-256 及正反案例
.venv/Scripts/python.exe tools/check_workflows.py --install --self-test
# 來源、依賴、Ruff、JavaScript、固定 GAS 契約
.venv/Scripts/python.exe tools/run_checks.py --checks-only
# 單組、全套合成測試與來源自測
.venv/Scripts/python.exe -m unittest discover -s tests -p test_resource_policy.py -v
.venv/Scripts/python.exe tools/run_checks.py --tests-only
.venv/Scripts/python.exe tools/run_checks.py --source-only
# 進度浮窗、任務狀態與背景辨識
.venv/Scripts/python.exe -B -m unittest discover -s tests -p "test_utility_controls.py"
.venv/Scripts/python.exe -B -m unittest discover -s tests -p "test_job_progress.py"
.venv/Scripts/python.exe -B -m unittest discover -s tests -p "test_capture_status.py"
# 跨科醫囑、當日重用、擷取及人工修訂
.venv/Scripts/python.exe -B -m unittest discover -s tests -p "test_order_index_reuse.py"
.venv/Scripts/python.exe -B -m unittest discover -s tests -p "test_cataract*.py"
.venv/Scripts/python.exe -B -m unittest discover -s tests -p "test_glaucoma*.py"
.venv/Scripts/python.exe -B -m unittest discover -s tests -p "test_retina*.py"
# 眼科資料打包、匯入與離線還原
.venv/Scripts/python.exe -B -m unittest discover -s tests -p "test_eye_*.py" -v
# 合成瀏覽器驗收及手動測試工作區
.venv/Scripts/python.exe -B tests/bot_sidebar_entry.py
.venv/Scripts/python.exe -B tests/bot_soap_entry.py
.venv/Scripts/python.exe -B tests/bot_dialog_entry.py
.venv/Scripts/python.exe -B tests/bot_biometry_entry.py --preview-dir output
.venv/Scripts/python.exe -B tests/bot_retina_entry.py
.venv/Scripts/python.exe -B tests/bot_glaucoma_entry.py
.venv/Scripts/python.exe -B tests/bot_eye_export_entry.py --preview-dir output/eye-export
.venv/Scripts/python.exe -B tests/bot_eye_offline_entry.py --preview-dir output/eye-offline
.venv/Scripts/python.exe -B tests/glaucoma_trend_ui.py
.venv/Scripts/python.exe -B tools/retina_export_smoke.py
.venv/Scripts/python.exe tools/browser_bot_fixture.py --review-patients 1000 --report-gallery --demographics --local-board
.venv/Scripts/python.exe tools/browser_bot_fixture.py --account-switcher --sheet-management --local-board
```

- 依[進階工具驗收表](ADVANCED_TOOLS.md#驗收)選測試，另見 [IVI 專項](RETINA_ANALYSIS.md#本機開發驗證)及[刀表契約](SHEET_SYNC.md#共用規格與驗收)。若本機有符合 `tests/fixtures/gas_contract.json` 的固定 GAS checkout，可為 `--checks-only` 或 `--build` 加上 `--gas-repo .build/gas-contract`。
- `bot_retina_entry.py`、`bot_glaucoma_entry.py`、`bot_dialog_entry.py` 和兩支 `bot_eye_*` 案例需要 Edge 及 Python Playwright。可用 `--browser-python` 指向裝有 Playwright 的 Python，或用 `--preview-dir` 保存合成畫面。
- `bot_dialog_entry.py` 在桌面滑鼠與窄版模擬觸控下開啟合成醫囑，檢查圓鈕旁的比較檔案數、一鍵開啟與返回焦點，以及進度浮窗、PDF、影像、清除確認與遮罩的操作順序。
- `bot_sidebar_entry.py` 在窄畫面驗證關閉手動輸入視窗後可略過失敗項目並開始檢閱。另從病歷檢閱分三次轉送五位合成病人至白內障，驗證新開工具、留在原頁追加與重用原畫面時均能自動抓完，並核對優先顯示的病人。測試將病人間的等待時間設為零，實際間隔、排程和暫停另以 `test_cataract_queue.py` 驗證。
- `bot_eye_export_entry.py` 以合成 SDK 驗收手打停頓後移焦查核、批次貼上、去重、前導零，以及保留失敗提示時仍只保存已核對的病人。另測群組全選與半選、醫囑表格的整列、整欄及單格勾選、7 個延伸項目另選、下載時縮小範圍、暫停與續跑、缺漏摘要、整批下載、爬蟲紀錄入口、窄畫面和唯讀重開。
- `bot_eye_offline_entry.py` 從資料庫管理直接匯入合成 ZIP，在暫存資料庫驗收病歷檢閱的其他醫囑、跨科單次數值、住院就診及三類上傳 PDF，另查白內障掃描 PDF、IVI 事審與 OCT 影像、青光眼、刀表候選、轉送及唯讀重開。檢查全程未嘗試連線院內。
- `bot_glaucoma_entry.py` 以合成 SDK 驗收自動排程、日期欄量測、視野單欄、雙檔比較、手動補登與刪除、自動擷取與逐頁核對、趨勢回看、窄畫面、跨工具返回和唯讀重開。`glaucoma_trend_ui.py` 直接用裝有 Playwright 的 Python 執行，離線驗證圖表互動、同日讀值去重及切換病人。
- 修改共用配色時，使用 `bot_sidebar_entry.py` 檢查桌面、平板及手機的功能面板、作用中項目、收合與展開按鈕對比，以及檢閱與白內障的病人列。`bot_retina_entry.py` 檢查 IVI 畫面的目前病人、轉送勾選與主程式背景。兩者都可用 `--preview-dir` 儲存合成畫面。`bot_glaucoma_entry.py` 和 `retina_export_smoke.py` 核對離線研討報告與眼別標記。分別測兩種檢視一起輸出、只輸出時間軸、只輸出趨勢圖，檢查未選來源不帶入、RNFL 同頁配對與單眼隱藏差值、Fovea 特殊值、圖表回看多頁 PDF 和列印。使用裝有 Playwright 的 Python 執行 `tools/retina_dialog_smoke.py`、`tools/retina_trend_smoke.py` 和 `tools/retina_export_smoke.py`，確認九區眼別方向、核對標記、預設 CST 及離線分區切換。
- `browser_bot_fixture.py` 每次啟動一個情境，印出本機網址，結束時清除暫存資料。以 `--library --ophthalmic` 驗收合成病歷與 PDF 比較，以 `--sheet-management` 驗收刀表管理。可用 `--lookup-failures --lookup-delay 5` 驗收慢查核、`--registrations` 驗收掛號。
- HTTP 測試共用 `tests/bot_http.py`，每案各用暫存資料庫。Node 介面測試共用 `tests/node_ui.py`。Google 重試測試以 `tests/sheet_fixtures.py` 模擬等待，核對次數和退避秒數。
- 驗證桌面與窄畫面、鍵盤與觸控、TAG 收合、SOAP 捲動、彈窗返回、漸進附件與選取。不得因背景更新重建未變動的圖片或 PDF 節點。院內及 Google 實際權限與寫入另在授權測試副本驗證。
- 白內障以 `test_cataract_order_scope.py` 驗證六位合成病人只有兩位需續跑、單眼 VAcC 表格及混合錯誤，以 `test_cataract_reads.py` 核對舊快取與缺項。爬蟲紀錄用 `test_activity.py` 驗證當頁讀取、跨帳號隔離、離線辨識及整批搜尋，再以 `bot_sidebar_entry.py` 核對同名任務的病歷號。辨識文字僅供目前帳號的活動頁顯示，不回寫任務、DEBUG 或效能紀錄。
- 檢閱 TAG 以 `test_keywords.py`、`test_review_activity.py` 驗證辨識、設定升級與舊任務，以 `test_surgery_timing.py`、`test_sheet_sync_core.py` 核對刀日、時間與自動寫入範圍。以 `test_sheet_sync_core.SchedulerTests` 驗證當日門診排程和立即同步，使用合成 SDK 及記憶體刀表檢查兩種 OP 寫法、舊標記略過、報到時間和 FU 綁定。以 `SyncCoreTests` 驗證舊排程改用 OP 與改期衝突。`test_review_contacts.py` 核對 A+P 電話不寫回基本資料。`bot_soap_entry.py` 以 Edge 及 Playwright 驗證桌面鍵盤、窄版觸控、完整原文與結構化欄位定位、同份病歷兩筆手術的分別跳轉，可用 `--browser-python` 指定環境。
- 非同步使用 `tests/async_helpers.py` 的共同期限，明確事件控制順序，`finally` 釋放並確認收尾。逾時診斷限不阻塞的安全計數、等待標籤與執行緒堆疊。大量合成資料可用 `Library.batch()`，被測操作或等待前先提交。

## 效能驗收

[匯出步驟與範圍](USER_GUIDE.md#效能紀錄)說明如何取得效能 ZIP。分析時先比對樣本數、工作量、時段與版本。使用 `hour`、`version`、`variant`、`tool`、`detail` 分組，重疊區間避免重複計算。

| 要判讀的問題 | 算法與限制 |
| --- | --- |
| 共用是否有效 | `counts.csv` 的成功取得量為 `cache + shared + network`，重用率取前兩者之和除以總量，分母為零時留空。直接讀本機索引未必經過共用服務。`cross_tool` 與 `forced` 是其中的觀察值，不再加總。來源 `origin` 只追溯本次執行最近 4,096 個資源。 |
| 等待是否值得 | `joined_wait` 表示等到其他讀取結束，`join_bypass` 表示另行繼續。等到發布仍要重新驗證。對照實際命中、`acquisition_error`（含取消）、`repairs` 及 `inference_hits`，不可直接相減推算失敗率。 |
| 流量與排隊 | `http` 含重新導向與重試，`attachment_http` 為其中的快速附件。`http_429` 與其餘 4xx 分計。`request_elapsed` 可能含後續重新導向且未完整讀完串流。主程式按 SDK 操作、IVI 獨立連線按傳輸取得名額。等待按入列類型記錄，`detail` 代表取得名額時的優先層級。另看 `queue_timeout` 與 `deferred`。 |
| 慢在何處 | 分開比對帳號與 IVI 資料庫讀寫、傳輸、排程及辨識。`first_ivi`、`first_va`、`first_oct` 量到本機可讀，未含畫面繪製。沒有結果即沒有該項樣本。 |
| 跨小時延遲 | `timings.csv` 單位為毫秒。平均用 `sum(total_ms) / sum(n)`。先合併相同 `le_*` 區間，從小到大累加到第 95 百分位，取箱上界並以實際最大值限制。`overflow` 為超過 300,000 ms。不可平均每小時的百分位。 |

新增指標使用 `workspace.gateway.performance.count` 或 `observe`，耗時傳入秒。名稱登錄於 `performance_history.COUNTERS` 或 `TIMINGS`。只准固定分類與數量，禁止識別碼、內容、路徑或 URL。`/api/performance` 顯示本次統計，`/api/performance/export` 用 `performance_export.py` 從每小時彙總重建 ZIP。匯出設定為當下快照。

`History` 在記憶體累積，帳號排程、登出或關閉時保存增量。`copy_database` 只對暫存副本呼叫 `include_pending`。測試跨次啟動、重複匯出、帳號隔離、唯讀及欄位排除，參照 `test_performance_export`、`test_databases` 和 `test_retina_databases`。

本機量測用 `python tools/benchmark_retina.py --sizes 20 80 160` 測累加 SOAP 與六張微型附件，驗證重送不新增版本。另有 `tools/benchmark_review.py --sizes 40 1000 5000 20000`、`tools/benchmark_efficiency.py`、`tools/benchmark_debug.py`。報告放在 `.build/`。分開看初次與重看、排隊與執行，合成結果無法代替院內實測。

## DEBUG 與問題定位

完整 DEBUG ZIP 僅在授權環境檢查。正常成功只留摘要，異常、部分解析、重試或 SDK 恢復才保存詳細證據。重試成功仍保留原失敗。操作見[問題處理](USER_GUIDE.md#問題處理與-debug)。

| 檔案 | 用途 |
| --- | --- |
| `debug.json`、`sdk-context.json` | 錯誤鏈、受影響項目、恢復結果、版本、編碼與請求關聯 |
| `operation-*.jsonl` | 按 sequence 追查 HTTP、重試、等待及重新登入 |
| `response-*.html`、`.bin` | HTML 為解碼後的 UTF-8，不執行。二進位可能保存原 bytes，遮罩後轉為 UTF-8 並標示。失敗內容仍可能包含醫療資料。 |

核對 `missing_files`、`incomplete_evidence`、截斷及校驗狀態。每份回應上限 4 MiB，操作暫存最近八份或 8 MiB，證據 16 MiB。單次 ZIP 最多 1,000 筆診斷、128 MiB 未壓縮證據。

`TEXT_DECODE_INCOMPLETE` 可核對 HTTP／meta charset、SDK 編碼及替代字元證據。成功時的造字摘要另記私用區碼位與 Windows CP950 對應。兩者均不含原文、鄰近位元組與位置。用相同 SDK 版本的純解析函式定位。

## 建置、CI 與發布

### 自動升版

`./build.ps1`、`tools/run_checks.py --build`、`--build-only` 和直接執行 `tools/build_exe.py` 都會在本機建置前同步版號。提交前可先執行 `python tools/versioning.py --write`，再用 `python tools/versioning.py --check` 唯讀核對。

| 產品變更 | 最低升幅 | 從 6.22.0 起 |
| --- | --- | --- |
| 不相容，提交標題如 `feat!:`、`fix(api)!:` 或內文有 `BREAKING CHANGE:` | 主版 | 7.0.0 |
| 新功能，提交標題如 `feat:`、`feat(ivi):`，或主介面新增 `data-tool` 入口 | 次版 | 6.23.0 |
| 其餘主程式、依賴或 EXE 組裝變更，包含 `fix:`、`perf:` | 修訂版 | 6.22.1 |
| 僅文件、測試或重建相同內容 | 沿用 | 6.22.0 |

工具從主線最近一次已提交的版本計算，同時核對上次正式標籤以來的最大影響。內測版號提交後即保留，後續修正仍會升版。尚未提交的功能若沒有新增入口，請在 `--write` 後加 `--bump minor`，不相容改動用 `--bump major`。指定值只提高最低升幅。

自動同步 `pyproject.toml`、`vghks_bot/__init__.py`、README 和 CHANGELOG。補寫或保留新版繁中說明，核對後與功能一起提交。工具不會把提交訊息複製到發行包，也不會代為暫存、提交或建立標籤。CI 使用完整 Git 歷史唯讀檢查，漏升、升幅不足或兩版 EXE 的 Windows 版本、封裝報告與目標版號不符時停止。淺層 checkout 先執行 `git fetch --unshallow`。

### 建置與發布

- 完整建置使用 `./build.ps1`。已有固定依賴與 actionlint 時可用 `python tools/run_checks.py --build`。依序執行工作流程、來源版本、依賴、Ruff、JS、GAS、合成測試、來源自測、PyInstaller、EXE 自測、封裝、ZIP 與 SHA-256 核對。
- 僅打包用 `python tools/build_exe.py --variant lite` 或 `--variant full`，同時建置兩版用 `--variant all`。標準版驗證文字層，OCR 版另以空白模型快取測影像 PDF。
- `tools/verify_repository.py` 的靜態資源來自 Git 索引及 `UNSTAGED_PUBLIC_ASSETS` 明列的公開檔。`tools/package_release.py` 只包入根目錄 README、CHANGELOG 及 Git 索引中的 `docs/*.md`。核對新增檔案、連結、第三方授權、空白憑證、自測檔名與雜湊。
- actionlint 1.7.12 會核對壓縮檔及工具 SHA-256，快取於 `.build/`，報告在 `.build/ci/actionlint.json`。CI 四組測試依 `tools/test-timings-baseline.json` 分配，同一類別留在同組。6.46.3 依三次 Windows CI 的各類別每案耗時中位數和現有案例數估算，改用模擬等待的 Google 測試另取本機三次實測中位數。彙總時重算分組，要求完整探索清單中每項恰好成功一次。

| 觸發 | 結果 |
| --- | --- |
| PR 到 `main`、手動 `windows.yml` | 完整 Windows 驗證、來源自測及固定契約 |
| `main` push | 驗證後建置、自測、封裝與上傳 Artifact |
| `v*` 標籤 | 核對同 commit 已成功的 `main` 產物，整理[跨版本說明](#github-release-說明)並發布，不重新建置 |

發布版不可覆蓋。Artifact 保留 14 天，過期時完整重跑同 commit。

### GitHub Release 說明

發布頁會整理從上一個正式版到本版的主要更新。以 `v6.25.0` 到 `v6.38.1` 為例，最後一次修正是 ZIP 重名，但摘要也要涵蓋新增的青光眼分析、IVI 趨勢圖縮放和研討報告輸出。

**撰寫 CHANGELOG。** 在每個 `## X.Y.Z` 章節下，用繁中條列使用者可見的變更。一項只寫一件事，指明功能、操作和結果。可用 `###` 指定主題，讓不同內測版的同名主題合併。影響較大的更新可在條目開頭用粗體標示。下例為合成版本。

```markdown
## 7.2.1

### 研討報告輸出

- 修正連續匯出時的檔名重複問題。

## 7.2.0

### 研討報告輸出

- **相對週數** 以最早勾選的日期為第 0 週，可同時顯示實際日期。

### 青光眼分析

- 新增「處方篩選」，可依藥物機轉檢視趨勢。
```

**選取範圍與重點**

1. 推送標籤後，`release.yml` 用 GitHub CLI 分頁讀取已發布的 Release。只採計在本次提交歷史內、版號較低的 `vX.Y.Z` 正式版，依發布時間取最近一筆。忽略草稿、預發版、只有標籤的內測版和其他分支。首次發布涵蓋現有版本紀錄。
2. `tools/release_notes.py` 比對前後兩份完整的 `CHANGELOG.md`。合併分支時，舊版號章節新增的條目也會入選。排除高於目標版號的章節、相同內容及自動升版的預設文字。正式發布讀取標籤所指的版本紀錄，本機預覽也會包含尚未提交的版本紀錄修改。摘要不採用 Git 提交訊息或個案檔案。
3. 未指定主題的條目依功能關鍵字分組。每個主題最多顯示五項，優先保留以粗體、`新增「功能名稱」`、不相容或重大變更開頭的條目，再選不同操作的更新。摘要沿用公開條目原文，請在預覽時核對術語、舊行為和適用版本。發布頁另附兩版 EXE、ZIP、校驗碼、更新注意事項、完整版本紀錄與跨版本比較連結。

**發布前預覽**

在專案根目錄執行。加上 `--github` 需安裝並登入 GitHub CLI，使用與正式發布相同的篩選方式。預覽不會建立標籤或修改 GitHub，亦不會回寫已發布的說明。

```powershell
# 離線預覽，依本機已合併、版號較低的最高 vX.Y.Z 標籤估算
python -m tools.release_notes
# 使用 GitHub 正式版清單，將預覽存到 .build
New-Item -ItemType Directory -Force .build | Out-Null
python -m tools.release_notes --github eyeduck-ai/vghks-bot --output .build/release-body-preview.md
python -m unittest discover -s tests -p test_release_notes.py -v
```

`tools/package_release.py` 會將離線預覽寫入 `dist/RELEASE_NOTES.md`。本機標籤可能不完整，也無法看出是否為草稿或預發版。正式發布先驗證同一提交的 Windows 產物與 `BUILD_INFO.json`，再以當下的正式版清單產生另一份 Markdown 到 runner 暫存目錄，交給 `gh release create`。已驗證的說明檔、兩個 ZIP、兩支 EXE 與校驗碼都保持原樣。

若 GitHub 查詢失敗、有舊正式版但無可追溯的標籤、目標章節缺漏或重複，或比對後沒有具體更新，流程會停止。請核對完整歷史、標籤、讀取權限和版本紀錄。本機缺少正式標籤時先執行 `git fetch --tags` 再預覽。網路問題排除後可重跑尚未發布的工作。請勿移動已發布的標籤。

### 舊版青光眼 ZIP

使用開發環境在本機驗證既有 `glaucoma-offline-v1` 資料包。請將引號內的路徑換成獲准讀取的 ZIP。IVI 資料包請用[舊版 IVI ZIP 驗證指令](RETINA_ANALYSIS.md#舊版-ivi-zip)。

```powershell
.venv/Scripts/python.exe -m vghks_bot.glaucoma_archive --verify "舊版資料包.zip"
```

`GlaucomaArchive` 唯讀核對格式、大小、SHA-256 和病人與就診歸屬。命令只回報驗證結果及成功時的人數。程式可透過 `read`、`soap`、`asset` 讀取病程、病歷與附件，用完呼叫 `close()`。驗證不會匯入主程式或連線院內。

### 建置產物核對

`BUILD_INFO.json` 綁定 repository、workflow、commit／tree、run／attempt、GAS 與核心版本、測試清單和產物 hash。先在暫存目錄核對 EXE、ZIP 內 EXE、自測報告與 `SHA256SUMS.txt`，再備份並更新 `dist/`。可用 `Get-FileHash .\dist\VGHKS-bot.exe -Algorithm SHA256` 複核。

正式版以同一標籤下的 `SHA256SUMS.txt` 為準。本機另行打包的同版 EXE 及 ZIP 可能有不同雜湊。更新 `dist/` 時請將兩版 EXE、ZIP 與校驗檔一起替換。

### Windows 安全性判定

目前兩版皆為未簽章的 PyInstaller 單檔，停用 UPX，執行時會解包至暫存目錄。若遭隔離，從 Windows 安全性保護歷程查偵測名稱、路徑和時間，核對官方發布雜湊。需複查時僅提交核對過的公開發行檔至 [Microsoft](https://www.microsoft.com/en-us/wdsi/filesubmission)。導入正式簽章時，先做 [Authenticode 簽章與時間戳記](https://learn.microsoft.com/en-us/windows/win32/seccrypto/signtool)，驗證後再自測、封裝和計算雜湊。

## 清理與依賴更新

先停止合成服務及建置。清理前確認 `.build/` 中的原始 checkout、工具快取、必要驗證報告和回復備份已保留。舊測試截圖、重複的測試輸出及 PyInstaller 暫存可按需清除。以下指令只預覽。

```powershell
./tools/clean.ps1 -KeepValidationReports -OldReleases -BrowserArtifacts -WhatIf
```

腳本拒絕連結及 junction。`-KeepValidationReports` 只保留 `.build/ci/`，`-OldReleases` 保留最新兩版正式 ZIP，`-BrowserArtifacts` 涵蓋 `.playwright-cli/` 和 `output/playwright/`。不要清除真實資料或仍需使用的 `.build` 內容。

升級 SDK 或核心時同步修改專案、鎖定檔與適用的 GAS revision，重新安裝並核對實際來源，跑完整測試、自測與封裝。不得提交憑證、病歷、HAR、效能匯出、診斷及建置包。
