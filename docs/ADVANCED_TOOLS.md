# 進階工具開發指南

[專案首頁](../README.md) · [架構與不變條件](DEVELOPMENT.md#架構與不變條件) · [IVI 整合經驗](#ivi-整合經驗) · [眼科資料打包](#眼科資料打包的讀取與匯出) · [驗收](#驗收)

新增工具先寫下四件事。使用者從哪裡選人？哪些資料已存在？最先看到什麼就能開始工作？離開畫面後哪些工作應該繼續？用下列流程核對入口、讀取與轉送。程式路徑相對於 `vghks_bot/`。

```text
門診選人、保存集合或其他工具轉送
  → ToolWorkspace → /sets/cohort → openModule → /tools
  → 驗證成員 → 先顯示本機結果 → 補查缺漏 → 分段更新
  → 勾選病人 → 加入待處理或加入並開啟
```

## 接入主程式

先選最小實作範圍。既有資料就能產出新摘要時，讀本機快照即可。比較既有數值與醫囑可用 `Analysis`。需要逐人排隊、逐張發布或保留人工核對時，可參考白內障與青光眼共用的 `cataract_queue.py`、[青光眼分析的資料重用](#青光眼分析的資料重用)或 IVI 的 `retina_queue.py`、`retina_workbench.py`，沿用主外框和資料服務。

以下以虛構的 `examCompare` 為例。選單、清單、路由、工作排程與轉送使用一致的模組識別字。

| 位置 | 接入與檢查 |
| --- | --- |
| `static/bot.html` | 註冊 `data-tool`。可從門診直接送入時一併加入 `data-use-tool`。 |
| `static/tool-workspace.js`、`review.py` | 登記名稱，沿用 `open`、`ensureSavedGroup`、`start`、`adoptModule`。更新 `Review.save_tool_state` 的允許清單，支援重開原集合。 |
| `static/bot.js`、`static/tool-bridge.js` | 在 `openModule` 設定標題並傳遞帳號、清單、模組與指定病人。通用頁使用 `#moduleFrame`，同步更新 bridge 的名稱及允許清單，避免回退到預設模組。 |
| 通用分析 | 依 `analysis_numeric.MODULES` 設定 `name`、`numeric`、`orders`。串起 `Analysis.options`、`PatientCollector.run`、`Analysis._results`、`static/analysis.js` 的 `analysisModule` 與 `#analysisView`。病人列可參考 `static/cataract.js` 的 `patientView`。 |
| 專用分析 | 以 `/tools?module=retina` 為例，在 `bot_server.py` 掛載專用頁。為頁面登錄靜態檔及帳號範圍 API，確認 `server.py` 與 EXE 封裝都能取得資源。 |
| 跨工具轉送 | 前端更新 `static/review-handoff.js` 的目標與 `receiveAnalysis`。後端核對 `HANDOFF_TOOLS`、`Review.handoff`、`cohort`、`remove_handoff`。同時驗證送入和送出。 |

**只登錄模組仍可能沒有資料。** 目前 `PatientCollector.run` 在有醫囑關鍵字時才進入 `examinations`。純數值工具需明確接入數值讀取，驗證沒有額外醫囑請求。白內障、青光眼和 IVI 從病人歷年醫囑辨識各自的檢查。單次數值、SOAP 的就診條件另行判定。擴充工具時依實際資料需求設定條件。

## 資料共用

每個帳號有自己的 `Workspace`。後端先核對目前資料庫、帳號、清單成員、調閱權限和完整就診識別。瀏覽器傳入的病歷號、舊進度或下載參照都不能單獨授權讀取。共用資源的識別包含影響結果的參數與範圍，勿加入只影響呈現的工具名稱。

| 所需資料 | 優先使用 | 更新邊界 |
| --- | --- | --- |
| 就診、SOAP、單次數值 | `workspace.resources.visits`、`soap`、`case_numeric` | 用完整 `VisitCase`，同日可有多次門診。索引過期不代表每次就診都過期。歷史完整內容持續沿用，今日時效見 `tool_policy.CACHE`。 |
| 歷年數值 | `resources.numeric_history` | 全科、單科及限定日期各有範圍。不可拿單科或缺頁回應覆蓋全科完整結果。 |
| 醫囑 | `OrderIndexes.current`、`required_steps`、`acquire` | 分開記錄查詢涵蓋範圍與單筆最新有效狀態。近期更新可修正舊醫囑，無法證明歷史資料已齊。 |
| 報告、附件 | `resources.prepare_cases`、`resources.branch`、`scanned_records.reuse_pdf` | 核對病人、報告參照、完整性與檔案雜湊。只補過期文字或缺少的附件。完整新版到齊後再撤下舊圖。 |
| 事審 | `retina_approval_cache.py`、`retina_reviews.ReviewLookups` | 先查同帳號資料。有篩選的結果可供檢閱，不能證明完整。缺漏在空檔補查，主動開啟時提高優先權。 |
| 影像辨識 | `ImageAnalysis`、`Processor.identity` | 依內容雜湊、處理器版本、頁面與適用範圍重算。分開保存原始資料、候選與人工值，失敗或未執行保留未知。 |

主程式 IVI 與青光眼分析依時間由新到舊查單次數值。`analysis_numeric.has_measurement_history` 只採表內可確認日期與眼別的非空值。視力（VA、VAcC）須有至少兩個量測日且包含較早日期，青光眼另需眼壓（含複測）符合相同條件，才停止後續單次數值查詢。未量測的門診日不視為缺頁。這項判斷只節省本次讀取，不保證表格完整。只在實際查詢的就診下保存原表，不代填舊門診快取、改寫解析狀態或省略 SOAP。IVI 保留眼科歷年索引、近期補查及指定缺漏修補。

歷年醫囑以 SDK 查詢的病人為範圍。就診清單成功回傳空集合仍可查詢。不以開立科別、就診類型或眼科門診是否存在篩除相關項目。舊病歷號須核對已授權的就診，單次醫囑和導覽連結仍須核對就診識別。沒有就診號和序號的直接附件以 PACS 申請號與 PDF 路徑區分。索引部分解析成功時可顯示已核對項目，逐次補查眼科門診仍無法證明全科歷年醫囑已齊。

白內障、青光眼及 IVI 的批次重用依 `tool_policy.checked_today` 判斷台灣日期，另核對帳號、病人、工具、完整性和涵蓋期間。醫囑以 `ORDER_SCOPE` 區分舊版眼科就診範圍。重開與追加時沿用同日已完成的結果，單人手動更新仍會重查指定範圍。進度與範圍都不能替代授權。操作見[追加病人和更新資料](USER_GUIDE.md#追加病人和更新資料)。

白內障清單從 `analysis_step_metadata` 判定就緒，輪詢不載入數值表全文。共用快取仍保留來源的 `parsing_issues` 及嚴格的重用限制。歷年數值因表頭跨欄而標為未完成時，僅在 SDK 確認資料可用、`issues` 為空陣列，且 `warnings` 全部是已核對的 `NUMERIC_HEADER_SPAN_MISMATCH` 時放行。相同代碼出現在 `issues` 仍是缺漏。另核對單次數值、眼科 SOAP、醫囑索引與報告附件。最新單人任務可接續時才提供續跑識別碼。

白內障的單份與批次 PDF 共用核對對話框。批次內的 `capture_id` 相同，前端須合併文件識別碼和檔案雜湊來區分每份草稿與修訂。後端 `preview` 重新核對成員、文件和本機檔案內容，再用 `retina_workbench.pdf_asset` 逐頁繪製。欄位位置只採用原始解析依據，座標相對於顯示頁面的左上角，量測值對應多個區域時只跳頁。核對用的框和儲存識別碼不放進交換檔。匯出可直接採用有效的人工修正，保留原始值，不能推定已交叉驗證。

以下範例在已驗證的帳號工作與批次中讀單次數值。`case` 來自已核對的就診索引，`readiness` 為同批次的 `analysis_fetch.ReadinessToken`。

```python
def read_measurement(workspace, cohort_id, mrn, case, readiness):
    member = workspace.analysis.cohort_member({"cohort_id": cohort_id, "mrn": mrn})
    if member.get("account_id") != workspace.account_id:
        raise ValueError("病人未指定給目前帳號。")
    return workspace.resources.case_numeric(mrn, case, readiness=readiness)
```

服務層保留 `Acquisition.source`、`assessment`、`saved_at` 判斷來源、新舊及完整性。頁面只接收所需結果。缺少共用資源時，在 `clinical_resources.py` 依 `case_numeric` 的方式實作 `load`、`fetch`、`save`，讓 `acquire` 管理合併、取消及失效。重查索引時不要對所有歷史內容傳入 `force=True`。

## 排程與續跑

1. **登記真正派送的任務。** 在 `tool_policy.CATALOG` 註冊工具、工作類型與可安全交錯的讀取。共用寫入目標的批次屬同一 `family`。通用 `Analysis.start` 經 `task_manager.task_kind` 仍派為 `analysis`，目前歸白內障。需要獨立焦點時，讓派送器依模組產生對應種類，並測混合模組和續跑。只改選單無法改變排程。
2. **交給共用服務。** `AccountQueue` 管批次啟動，`AccountGateway` 與 `NetworkGate` 管院內請求。實際工作執行緒帶入 `gateway.task_context` 和取消事件。只有使用者正在等的單次互動使用 `gateway.foreground()`。外框經 `/tools/focus` 提交焦點。即時操作、聚焦工具、其他背景、空檔補查依序處理。
3. **只在安全邊界換人。** 入列或繼續時重驗成員及時效，先讀本機再補缺。選人時調高該人優先權，讓已送出的請求完成，切換後重新確認病人。輪詢只讀進度。大清單可用 `Batch.snapshot` 游標取變動列，游標失效才重取清單。
4. **保留可恢復的結果。** 暫時失敗由 `resource_gaps.retryable` 判斷。短批次可在批尾補查一次，跨次缺漏參考 `GapLedger` 的範圍與次數上限。遇 `should_pause`、調閱或登入問題依原流程處理。續跑要重建有效參照，不能保存密碼、調閱理由或直連網址當授權。
5. **處理生命週期。** 離開畫面可停止輪詢，已排程工作可續跑。暫停保存進度，取消單一訂閱不牽連其他讀者。登出、移除病人或清除資料時停止相應工作，失效結果不得回寫。新增儲存結構時驗證版本、備份、還原和清除。獨立連線及附件規則見[開發指南](DEVELOPMENT.md#架構與不變條件)。

**轉送後的整批下載**　`Review.handoff` 只保存成員與來源。白內障、青光眼、IVI 的「加入並開啟」由工具頁送出整批 `start`，首位病歷號只用於定位與優先處理。同一清單追加時，先核對成員是否已在待辦中，執行中或等候下一位時也要補入新人。單人選取和手動更新維持原範圍。

「加入待處理」留在原頁，由 `review-handoff.js` 在轉送成功後向對應的帳號佇列送出 `background: true` 的整批 `start`，不指定優先病人。白內障和青光眼在同工具另一份清單完成後重讀待處理清單，IVI 沿用原有下載順序，等手動作業結束後再接續。排程失敗仍保留已存清單，不能重送轉送寫入。暫停、唯讀、離線與調閱限制照常生效。這不會啟動刀表寫入、病歷檢閱或眼科資料打包。

## 介面與轉送

門診「手動加入病人」和進階工具「病人來源」共用 `adaptive-identifiers.js` 的 `PatientTokens`。手動輸入時，按 Enter、輸入分隔符號或將焦點移到頁內其他位置才查核。貼上完整號碼可直接查核。草稿、輸入法組字和待查核項目（含暫停待續）會阻擋開始。只有 `resolved` 的新病人會加入清單，失敗項目保留提示、重試和移除操作。保存或開始時仍須有病人，後端照常重驗成員。

| 操作 | 沿用方式 |
| --- | --- |
| 主畫面 | 使用 `workspace-shell.css`、`workspace-content.css`、`workspace-sidebar.js` 和 `clinical-ui.css`。保留標題、病人數與修改清單入口。 |
| 功能面板 | 主程式使用 `workspace-shell.css`。墨藍底限於 `#featureSidebar` 和收合、展開按鈕。以 `.active` 與 `aria-current="page"` 同步標示白底導覽項目。帳號選單、病人欄與內容區維持淺色。 |
| 配色 | 先載入 `palette.css`。畫布、卡片、表頭依序使用 `--ui-canvas`、`--ui-surface`、`--ui-subtle`。主要操作用 `--ui-accent`，選取用 `--selection-bg`、`--selection-border`，鍵盤焦點用 `--ui-focus`。眼別用 `--eye-od`、`--eye-os` 搭配文字或形狀。注射、處置、處方與警示保留各自語意色。 |
| 換人及勾選 | `.patient-workspace` 配窄版 `.patient-rail` 與主區。列內分開 `.patient-rail-check` 和 `.patient-rail-item`，以 `aria-current` 標示目前病人。搜尋、換人、收合不清掉勾選。收合後整條窄欄可展開。 |
| 轉送 | 參照 `static/retina-shell.js` 的 `bot:analysis-handoff`。外框核對同源、目前 frame、帳號、工具及清單，再送 `/tools/handoff`。伺服器重建成員、去重、保留來源，拒絕跨帳號、已移除、回送自己及唯讀寫入。提供「加入待處理」與「加入並開啟」。 |
| 快速判讀 | `ClinicalUI` 提供姓名、病歷號、年齡和比例元件。低頻選項收進設定，警示用數字或可存取圖示。參考 `progress.js` 區分等待、部分完成、無資料及失敗。只更新變動列，延遲回應須比對目前帳號、病人、條件與請求序號。 |
| 開啟來源 | 沿用 `report-gallery.js`、`file-compare.js`、`soap-view.js`。單欄圖片不可裁切，放大後仍能切換同份報告。關閉詳細來源後回原列，保留捲動、篩選、勾選和未儲存草稿。外部文字用 `textContent`。 |

**進度與通知**　由主程式的 `UtilityDock` 集中顯示。用 `attach` 登記明細、`update` 更新已完成數與總量，狀態轉換時用 `notify` 傳入簡短文字。不同單位分開呈現。圖示與進度通知使用固定名稱，避免帶入病人識別或原始錯誤。工具頁沿用既有帳號驗證及輪詢。切換帳號時清除通知，切換對話框只移動共用容器，保留報告尺寸、捲動與工作。確認、登入與診斷視窗維持原本的隱藏規則。

主程式與各工具頁共用 `dialog-dismiss.js`。浮窗展開時，`UtilityDock` 先處理遮罩按下、Esc 或對話框取消事件。只有未被處理、從遮罩開始又在遮罩結束的點擊才會請求關閉最上層對話框。影像沿用一般指標事件，原生 PDF 以焦點移入內嵌文件判斷。新增工具時請沿用共用處理，避免另綁遮罩點擊直接呼叫 `close()`。需選擇調閱用途等確認視窗加上 `data-utility-dock="hide"`，不可點遮罩關閉的表單或編輯狀態使用 `data-backdrop="keep"`，並保留既有的 `cancel` 保護。

獨立頁面與工具框架須各自載入色票。單檔研討報告會內嵌色票，白內障術前 ZIP 則在 `_viewer/` 內附上同一份色票。驗收時請斷開外部連線，檢查解壓後的首頁和病人頁、單檔報告與趨勢圖。

### IVI 與青光眼共用的檢閱流程

`ClinicalUI.patientFacts` 依既有成員欄位顯示複製病歷號、年齡與性別。換人重建，輪詢未變時保留焦點。時間軸依眼別和展開欄位判斷有報告的日期，分開記錄收合的日期、收合的欄位，以及並排展開附件的報告。勾選覆寫以原始項目識別保存，手動選取即使暫時隱藏仍須列在摘要。

- `clinical-timeline.js` 共用日期列、欄頭捲動、跳日定位與報告展開。兩者使用相同的 `rt-tools`、`rt-filter` 和 `rt-day`。日期列和欄頭可收合，報告直接呈現內容。IVI 依眼別對齊數值和影像，青光眼在日期欄排列兩眼量測，處方與手術列在不分眼的影像欄下方。沒有影像的日期不保留空白影像格。
- `clinical-image-viewer.js` 共用卡片翻頁、報告放大、鍵盤、縮放及 PDF 預覽。各工具傳入已授權的附件，IVI 保留眼別與人工核對，青光眼保留跨日期檔案比較。整欄的展開按鈕與勾選標籤分開，避免收合改動手動選取。
- `clinical-time-window.js` 共用量測與視力刻度控制、日期明細、鍵盤導覽及圖例，以 UTC 日數記錄兩張圖的可見區間。IVI 主畫面依今天回推 18 個曆月篩選資料，手動切換日期範圍後先看該範圍全期。青光眼依末筆回推 18 個曆月，輸出頁首開全期。兩邊都支援 6、12、18 個曆月和全期，遇月底取目標月份最後一日。時間滑軌只平移或縮放本機圖表，與補抓範圍、影像時間軸篩選及輸出勾選分開。
- `clinical-export.js` 共用核對摘要、選用遮蔽、PDF 逐頁傳輸、影像編碼和單檔 HTML 序列化。兩種輸出頁共用 `clinical-paper.css` 和內嵌的日期與欄位收合、影像翻頁、跳回當日及列印時的圖表尺寸調整。桌面欄頭與內容共用欄寬設定，由內容區的實際溢出量決定橫移提示與兩端按鈕狀態。影像視窗透過 `ClinicalImageViewer.zoomSource` 內嵌主程式的縮放與百分比控制，不載入工作區或附件服務。收合與「只看有報告的日期」只影響螢幕上的時間軸，列印仍保留所有入選頁。各工具先依選取建立病程，只帶允許的數值、標記與影像。預設同時顯示實際日期與相對週數，取消日期時只保留相對時間。圖表的日期標籤與定位鍵分開處理。時間軸和趨勢圖均以入選項目最早日期為第 0 週，不沿用主畫面基準日。姓名、病歷號、SOAP、附件網址和工作區憑證均不寫入。圖內印字由使用者核對，必要時手動遮蔽。
- 兩種單檔報告的時間軸與大圖共用 `photoPager`。翻頁時先解碼目標圖，確認仍在同一視窗且為最後一次要求才換圖並更新張次。解碼失敗保留原圖。大圖沿用縮放控制與原有影像節點，關閉時才同步時間軸。窄畫面保留頁面垂直捲動，大圖內才接手雙指縮放與放大後的單指平移。用 `tools/retina_export_smoke.py` 的合成 FAG 驗收延遲解碼、連按、關閉與觸控。
- 未遮蔽的一般 JPEG 移除 APP、COM 與檔尾附加資料後保留原編碼。需套用轉向或色彩設定、格式不符、已遮蔽及 PDF 各頁走像素重繪。確認瀏覽器輸出為 WebP 的 VP8L 無損區塊才採用，否則退回 PNG。依各張的受限 MIME 與分段 Base64 寫入報告，不把已遮蔽影像的原始位元組附在網頁內。
- `retina_workbench.pdf_asset` 在各工具核對授權與附件歸屬後才共用。主程式核對目前資料庫、帳號、清單、病人與內容雜湊。

## IVI 整合經驗

這組驗收故事保留從獨立原型到主程式的關鍵決策。新工具可換掉檢查種類與領域規則，重用操作節奏。

| 情境 | 當時的取捨與可重用原則 |
| --- | --- |
| 週一開 OCT，週四才執行，週五查病歷 | 「更新今日影像」會漏掉跨日資料。以最近就診銜接後續執行，影像依執行日排列。回到另一工具也要看見新狀態。完整舊 SOAP 和單次視力不重抓。 |
| 已選整批，醫師先叫到第八人 | 送入後自動處理，手動更新留給臨時重查。點第八人先看本機及近期結果，第一張 OCT 可用就發布。其餘影像與事審在背景續抓。分開量首筆可讀與整批完成。 |
| 歷年視力超過預設下載期間 | 下載、顯示和匯出各自控制。時間軸與趨勢圖預設近 18 個月，VA、影像、OCT 九區厚度 和注射共用日期篩選。背景回填保留同一人的顯示區間。針次、間隔與區間外提示共用完整的已知分眼紀錄。切換期間、延伸至相鄰注射和勾選都不觸發院內請求。 |
| 比較同日治療前後 | 在真實外框驗收。兩眼 OCT 並排，次要檢查收合或橫捲。同眼視力、影像及注射對齊。注射放在影像下方表示閱讀順序，缺少時刻時不推造時間。 |
| SOAP 累加或計價與實打不同 | 依事件日和眼別去重，較新的明確病歷優先，保留警示和舊依據。同日分眼編修，可查看詳細 SOAP 後返回。計價、申請與實際施打分開判定。其他工具需自行定義來源優先序，詳見 [IVI 核對](RETINA_ANALYSIS.md#核對全部-ivi-紀錄)。 |
| 看診與研討使用同一份資料 | 看診由新到舊，研討由舊到新。輸出只由勾選結果建立時間軸與趨勢圖，可從標記開啟所選原圖。雙眼共圖只輸出一次。缺 OCR 時隱藏厚度功能，保留已核對資料。 |

## 青光眼分析的資料重用

青光眼與白內障共用 `cataract_queue.EyeAnalysisQueue` 的排程、暫停和續跑。各子類別定義工具名稱、日期和完成條件，在同一帳號排程器內逐人派送。青光眼另存 `glaucoma-coverage` 描述下載範圍與缺漏，切換清單仍能讀取近期的部分結果。狀態輪詢只讀索引及修訂摘要，選人後才載入該人病程。

**已下載影像的數據擷取**　主程式 OCR 版顯示本機資料後，向帳號工作區登記已開啟的清單與病人。即使尚無附件也能登記。IVI 的 `RetinaCapture` 和青光眼的 `GlaucomaCapture` 各以單一背景執行緒處理該帳號的待辦。下載寫入後再通知，合併同一病人的更新，沿用同版結果。兩者共用 `ImageAnalysis`、本機模型和 `ClinicalImageViewer` 的左右核對模式。辨識不向院內發出新請求。

換人、離開工具或切換帳號時，只清理畫面計時器和過期回應。保留已排工作與後續新圖通知，寫入前重驗授權及來源。暫停批次會暫停該批自動辨識。登出、撤銷成員或清除相關資料時取消對應待辦。主程式從既有狀態查詢取得各工具的記憶體計數和近期通知，包含白內障手動開始的 PDF 擷取。其他已開啟的帳號只合併為匿名狀態，不夾帶工具、病人、來源、錯誤內容或可操作的識別碼。

**IVI 九區厚度**　`retina_vision.py` 以版型、眼別及印刷文字定位，核對表格與圖中同區讀值，鼻顳側隨眼別鏡像。中央與八區獨立採信。人工值依影像、單眼與欄位覆寫，不改原始候選。`RetinaTrend.reading` 共用眼別、單位及數值檢查，趨勢圖的分區勾選只影響顯示及輸出時的初始圖表，不裁掉入選影像的厚度。

**單檔研討報告**　兩項分析共用 `clinical-export.js` 的檢視選項，和原有資料勾選分開。僅匯出趨勢圖時，仍依遮蔽設定附上已選影像供離線檢閱。僅匯出時間軸時不嵌入圖表程式。青光眼隨所選來源頁附上目前讀值與核對狀態，省略已覆寫的候選、辨識座標與內部識別碼。

**青光眼資料與核對**

- `glaucoma_vision.py` 分別驗證 RNFL 平均、上方與下方的列名、眼別、單位及兩次讀值，VF 對照標題、眼別、單位、整列與數值裁切，GPA Summary 僅取當次。正負號及小數點須一致。VF 的 Fovea 只接受有標籤的整數或原文狀態 `Off`、`<0`，後兩者不得轉為數字或參與刻度計算。回傳頁面相對位置，無法確認時留空。
- `GlaucomaTrend.withDifferences` 只在同一份報告、附件、頁碼及 RNFL 項目內配對。兩眼各有一筆才計算 OD−OS。差值隨核對值重算，不另存為 OCR 讀值，禁止用同日跨頁或跨附件資料補足。
- `glaucoma_capture.py` 依來源報告、附件雜湊、版本與類別重用結果。處理前重驗病人、執行日、附件歸屬與內容。推論時不占用資料庫交易，寫入前重驗清單、來源、清除與核對版次。帳號資料庫的 `analysis_steps` 分開存放原始讀值和逐頁修訂，清空整頁也保留修訂。OCT、VF 分開標記辨識版本。逐頁保存核對涵蓋的欄位，升版新加入的 RNFL 分區與 Fovea 仍須核對，舊有修訂與已清空欄位保持原狀。

- `analysis_fetch.PatientCollector` 分別核對歷年醫囑的病人及單次讀取的眼科門診。使用共用就診清單、單次數值、完整 SOAP 和醫囑索引，缺藥囑結構時才補查原病歷。影像以執行日呈現。更新近期報告只補缺少的附件，更新失敗保留相同執行時間的已存圖並標出未齊。
- `glaucoma.py` 以帳號、清單、病人和就診重建本機病程。文件讀取再驗證報告與附件關聯。OCT、VF、Color、Pachometry 各用單欄，同日 VF 依報告分卡，卡內依附件翻頁。無 Pachometry 時不預留空欄。眼別篩選限量測、處方及處置，不推論影像眼別。
- 從已核對的病人歷年醫囑提取已執行且有實際日期的 Iridotomy。以共用的 `ClinicalResources.surgery_index` 取得 PRQ 手術清單，用手術日、手術名稱或標題辨識 Trabeculectomy。青光眼分析不需另抓手術 PDF。IVI 專屬連線和一般帳號讀取共用索引，背景作業仍由原佇列調度。
- `glaucoma_manual.py` 僅編修手動紀錄。主程式以帳號資料庫的 `bot_documents` 保存 `glaucoma_manual`，以病歷號跨清單重用。寫入交易內重驗病人和清單資格，檢查資料庫、帳號、清單本身的修訂、病人、清除與手動版次。背景佇列另存進度不會使表單失效。唯讀模式不接受寫入。顯示時才合併來源，手動項目各自勾選，研討報告不帶備註，預設隱藏自填品名和手術名稱。
- `glaucoma_drugs.py` 只處理結構化藥囑，慢箋依 `chronic_period_index` 連回該列的期間。每列僅產生一筆處方，`mechanisms` 與 `ingredients` 按位置配對。複方可由任一成分篩出，不展開成兩筆事件。口服 Acetazolamide 同時核對藥名與途徑，不填眼別。高滲透壓藥物按高榮英文藥名一、中文品名及代碼辨識，名稱、代碼與已知途徑衝突時略過。Isobide 內用液只用有劑型的品名或對應代碼，以免混入近同名錠劑。這類藥物不分眼，Mannitol 不依相鄰日期推論連續用藥。就診、量測、報告和處方分別保留各自的日期。操作及品項見[依藥物機轉看處方](USER_GUIDE.md#依藥物機轉看處方)。
- 慢箋期數保留明印與 SDK 推估的差異，雙倍包裝不能從單次用量猜測。同次同品同眼的明確補開另記期間，原始列全部保留。時間軸只列開立當日，趨勢圖僅在繪圖時連接同品同途徑且眼別明確或口服、重疊或相隔至多七天的已知期間。各次來源的點選範圍、實際處方起迄與當日涵蓋判斷獨立。
- 主程式與舊版 ZIP 讀取模組共用 `project_measurements`，保留原始讀數，明確的戴鏡註記另存為 `correction`。只有 SDK 能核實可對齊、且警告限於非 VA／IOP 眼科表格時，檢閱時才略過該來源的數值警告。下載包、原表及共用快取的完整性維持原判定。

青光眼分析只查 PRQ，不呼叫事審服務。IVI 仍使用 `retina_download` 的調閱、查詢與附件校驗。舊版青光眼 ZIP 由 [GlaucomaArchive 唯讀驗證](DEVELOPMENT.md#舊版青光眼-zip)並整理病程，與[舊版 IVI ZIP](RETINA_ANALYSIS.md#舊版-ivi-zip)分開處理。

## 眼科資料打包的讀取與匯出

`eyeExport` 在門診系統沿用 `ToolWorkspace` 和已保存集合，可接收 `Review.handoff`。選取集合後建立或重用同帳號、同一成員順序的分析清單。外框的 `JobProgress` 顯示抓取狀態，工具頁以 `/eye-export/status` 讀取批次統計與缺漏，提供整批下載，不提供病人清單或轉出。從爬蟲紀錄開啟時，`task_id` 指向原批次。後來轉入的病人不會自動加入舊批次的下載。

批次貼上的識別核對保留 `resolve` 結果格式，以 `eye_resolve` 派入帳號背景佇列。單筆核對仍可優先執行。`EyeExport` 以 `eye_export` 派入 `AccountQueue` 的 `charts` 類別。每批只用一個背景任務，附件沿用 SDK 的一般請求節奏。續跑略過該批已完成的病人。自動開始時，`EyeExport.existing` 核對成員順序、選項及清除紀錄，已完成批次僅在 `CACHE.today_seconds` 內直接沿用。手動檢查新紀錄時，逐項核對共用資料時效。其他分析的當日完成標記無法證明打包所選範圍都已取得。

### 抓取與範圍核對

- `eye_patient.py` 用同一套篩選規則處理抓取與本機投影。從已驗證的就診索引核對舊病歷號及完整就診識別，眼科門診逐次使用 `resources.soap`、`case_numeric`，其他科門診僅依選取逐次讀取 `case_numeric`，另取全科 `numeric_history`。保留來源空白證明，不以空白覆蓋既有 SOAP。
- `eye-options.js` 共用抓取和下載選項。群組、列與欄的勾選狀態由子項計算。選項隨任務保存，續跑沿用原範圍。下載只能縮小範圍，伺服器拒絕放寬選取、不完整的分類表或不相容的組合。
- `order_display.order_category` 沿用病歷檢閱的分類。六類眼科檢查和其他醫囑（`non_eye`）各有獨立的 `order_<類別>_text` 與 `order_<類別>_files`。任選一格才需要醫囑索引。只選附件時保留醫囑識別，找到附件所需的文字不寫入 ZIP。
- `OrderIndexes.history_queries` 供應全科歷年與超出索引期間的早期門診查詢。打包另補逐次眼科門診，勾選「其他醫囑」時再納入其餘門診。各類共用同一輪查詢。報告明細、文字、PACS 和 PDF 使用共用讀取，文字模式的 `history-order-text:` 不覆蓋完整附件清單。
- `inpatient_visits` 只收錄 `get_visit_cases` 已核對、截至今日的 A 類就診。依 [SDK 就診介面](https://github.com/eyeduck-ai/vghks-sdk/blob/main/docs/VISITS.md)，`get_soap` 和 `get_case_orders` 限 O 類。住院和急診醫囑僅取歷年索引可核對的項目。不可更改就診類型取得全文。
- `eye_scans.py` 從 `ScanArchive.history_catalog` 一次取得上傳索引，依 `scan_type` 收錄眼科掃描或另選的入院、出院與病程 PDF。僅採明確分類，不依檔名或相近日期推定住院歸屬。只選住院文件無須查就診清單。離線依原始分類、病人和選項重新驗證，`packaged_complete` 僅代表包內範圍。白內障的清單、單檔、原檔下載與生物測量只讀眼科掃描。
- `eye_approvals.py` 透過 `review_source` 與 IVI 共用依病人及核定結果核對的事審資料，僅補讀必要項目。讀取時採計同帳號當天已完成的最新回應時間，避免時鐘精度造成剛保存的回應暫時不可見。匯出只保留 IVI 摘要使用的案件欄位，還原時重驗病人、申請序號、核定及醫囑，不建立追蹤。
- `resources.surgery_index` 和 `surgery_record` 核對手術、病人與 PDF 參照。使用者明確勾選全科手術時，從同一份 PRQ 回應更新眼科索引，另以 `surgery-index:all` 保存含其他科別的結果。IVI、青光眼和預設匯出只會讀到眼科項目。若眼科索引已涵蓋全部來源筆數，可直接重用。

### 整批下載與離線還原

- v4 的 `manifest.json` 記錄實際選取，每筆醫囑記錄 `order_type`。匯入時用名稱重算分類，核對文字與附件範圍。僅選部分檢查時不得標記為完整眼科索引。v1 至 v3 的 ZIP 與舊任務均關閉七個延伸選項，沿用原文字及附件範圍，v1 不自動啟用掃描或事審。
- 歷年眼科醫囑有就診號卻找不到對應就診時，只接受與查詢病歷號相符的項目，以 `history_only` 標示。舊病歷號及有就診號的「其他醫囑」仍須核對就診。無就診號與序號的直接附件以 `direct_digest` 保留區分同日同名醫囑所需的摘要，匯入時配合病人及醫囑欄位重算識別碼。ZIP 不帶入 PACS 連結或院內 PDF 路徑。
- 進度項目只保留識別、計數、缺漏與核對狀態。輪詢不傳 SOAP 或附件。暫停後若使用者清除了來源，必須明確重新開始。`eye_archive.py` 在唯讀快照內產生 ZIP，逐人查核檔案歸屬、大小及 SHA-256，結束前重新核對帳號、清單、權限與清除紀錄。檔案格式和使用限制見[操作指南](USER_GUIDE.md#眼科資料打包)。
- `/api/databases/import-eye` 接收原始 ZIP，驗證本機 Session、CSRF、資料庫代碼及獨占操作權。`DatabaseManager` 串流寫入暫存目錄，`eye_import.py` 只讀協定指定的項目，核對清單、路徑、來源病歷號、檔案大小與雜湊。驗證成功後才登錄獨立資料庫。校驗碼只能驗證內容一致性，仍須確認來源可信。
- `eye_restore.py` 從臨床欄位重建共用病歷、數值、所選醫囑、附件與 IVI 工作區。保留來源時間、舊號、就診身分和缺漏，不把所選範圍標為全科完整。既有 v1 缺少 `lookup_mrn` 和醫囑就診欄位時，仍須核對病人歸屬和醫囑識別。匯入後以同一集合建立病歷檢閱結果與工具預選清單，保留個別工具的轉送清單。
- 其他科門診單次數值和住院就診只供檢閱，不併入白內障或 IVI 的眼科門診。一般資料庫的白內障分析可查跨科歷年醫囑。在眼科 ZIP 測試庫中，`Analysis.cataract_sources` 僅採能明確連回眼科門診的醫囑，包內其餘項目仍可從病歷檢閱開啟。
- 離線標記 `eye_offline` 跟隨新資料庫保存，重開或複製仍生效。匯入不接受帳號、憑證、外部網址或原始資料庫。可編輯的測試庫允許本機辨識、核對及備註，阻擋院內登入、連線補抓及對外同步。

## 驗收

用合成資料先驗證下列相關情境。測試路徑相對於 `tests/`，執行指令見[測試與瀏覽器驗收](DEVELOPMENT.md#測試與瀏覽器驗收)。

| 情境 | 預期結果 | 參照 |
| --- | --- | --- |
| 急診、住院、無對應就診及舊病歷號 | 納入各工具指定項目，阻擋不符病人或就診的連結，保留同日不同附件。 | `test_cataract_order_scope.py`、`test_glaucoma.py`、`test_retina_orders.py` |
| 同日追加、重開、跨日及手動更新 | 完成者無重複批次讀取，未完成或未涵蓋的範圍仍可補查。單人更新不重啟全批。 | `test_cataract_queue.py`、`test_glaucoma_queue.py`、`test_retina_queue.py`、`test_review_incremental.py` |
| 病歷檢閱與進階工具雙向轉送，間隔超過 60 秒 | 已驗證的完整歷史 SOAP 與單次數值各新增 **0 次**院內讀取。允許身分及近期索引查詢。 | `test_retina_shared.py`、`test_order_index_reuse.py` |
| 同資源多讀者、跨日補執行、照片更版 | 相同範圍可重用，不同帳號互不混用。缺一張只補該張，下載中斷仍保留可讀照片。 | `test_resource_policy.py`、`test_retina_projection.py` |
| 本機辨識中切換病人、工具或帳號 | 先前開啟的病人接續處理新圖，未開啟者不加入。窄螢幕可見進度與通知，取消不誤報完成。 | `test_capture_status.py`、`test_retina_capture.py`、`test_glaucoma_queue.py`、`bot_glaucoma_entry.py` |
| 懸浮圖示與報告 | 勾選後可從圓鈕旁直接查看比較，拖移後兩個按鈕均可用。遮罩首擊或 Esc 先收合浮窗，再次操作才關閉一般報告。點 PDF 或影像保留原報告，浮窗內方向鍵不翻頁，確認視窗隱藏圖示。 | `test_utility_controls.py`、`test_job_progress.py`、`bot_dialog_entry.py`、`bot_biometry_entry.py`、`bot_glaucoma_entry.py`、`bot_retina_entry.py` |
| 前景插隊、暫停、取消、登出 | 背景能續跑，寫入不被越過，調閱等待不占名額。 | `test_request_scheduler.py`、`test_task_focus.py`、`test_cataract_queue.py` |
| 換人、勾選、重複轉送、成員撤銷 | 選取與焦點獨立，舊回應不覆蓋目前病人，失效清單不可用。 | `test_tool_handoff.py`、`test_handoff_selection_ui.py` |
| 實際外框、窄視窗、開圖、返回及離線 | 單欄無裁切，核對草稿保留，普通版與 OCR 版可各自運作。 | `bot_retina_entry.py`、`test_retina_lazy.py` |
| 白內障單份與多份 PDF | 欄位跳頁與框選、縮放、換檔、修正、選擇輸出類別、窄畫面及轉送。 | `bot_biometry_entry.py`、`test_cataract_biometry.py`、`test_cataract_reads.py` |
| 青光眼處方、視野單欄、補抓及轉送 | 同日就診各自連回 SOAP，慢箋保留起迄日，切換眼別仍顯示全部報告，唯讀只檢閱。 | `test_glaucoma_drugs.py`、`test_glaucoma.py`、`test_glaucoma_queue.py`、`bot_glaucoma_entry.py`、`glaucoma_trend_ui.py` |
| 舊版青光眼 ZIP | 核對格式、名單、附件校驗碼及病人與就診歸屬。驗證失敗不得輸出病歷或路徑。 | `test_glaucoma_archive.py` |
| 眼科資料打包 | 分類範圍、其他科數值、跨科與逐診醫囑、住院就診及三類 PDF、掃描 PDF、事審、同日多診、舊病歷號、雙向重用、限流、調閱權限、暫停登出、附件損壞、來源撤銷、整批下載、隔離匯入及離線重開工具。 | `test_eye_export.py`、`test_eye_extended.py`、`test_eye_inpatient_scans.py`、`test_eye_order_scope.py`、`test_order_display.py`、`test_eye_oct.py`、`test_eye_scans.py`、`test_eye_approvals.py`、`test_eye_import.py`、`test_eye_restore.py`、`bot_eye_export_entry.py`、`bot_eye_offline_entry.py` |
| 舊版 IVI ZIP | 驗證指令唯讀。匯入時核對病人歸屬與附件，遇到錯誤整批回復，重新匯入保留人工核對。 | `test_retina_workspace.py` |
| 首次、已有快取、同時查詢、單一缺漏 | 分別核對請求數、等待、首筆可讀時間和資料完整性。 | `test_retina_clinic.py`、`test_performance_export.py` |

設計紀錄可直接在任務或變更說明填寫以下四行，避免再建立一份重複指南。

- 使用入口、清單來源、轉送目標及離線需求
- 首筆可用結果、整批完成條件、讓路與停止邊界
- 資料識別、更新條件、衝突處理與人工核對
- 預設畫面、返回狀態、輸出範圍及驗收時的預期請求數
