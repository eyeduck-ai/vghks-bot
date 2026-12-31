# VGHKS-bot

[![Windows build](https://github.com/eyeduck-ai/vghks-bot/actions/workflows/windows.yml/badge.svg)](https://github.com/eyeduck-ai/vghks-bot/actions/workflows/windows.yml)

VGHKS 院內系統的 Windows 本機工作台。版本 **6.54.2**，提供門診病歷檢閱、眼科資料打包、白內障術前分析、IVI 病程比較、青光眼分析、手術與刀表、事審及薪資查詢。各帳號分開保存資料，同帳號的工具共用病歷、數值、報告附件與請求排程。

## 下載與更新

從 [最新正式版](https://github.com/eyeduck-ai/vghks-bot/releases/latest) 下載 Windows x64 的 EXE，或選含操作文件、授權與驗證結果的 ZIP。用同一版的 `SHA256SUMS.txt` 核對檔案。更新內容見[版本紀錄](CHANGELOG.md)。

1. 將 EXE 放在可寫入的資料夾。標準版 `VGHKS-bot.exe` 支援文字型 PDF。需要擷取掃描 PDF、[IVI 九區厚度](docs/RETINA_ANALYSIS.md#眼別與-oct-厚度辨識)或[青光眼 RNFL 與視野指標](docs/USER_GUIDE.md#擷取及核對-octvf-數據)時，請選 OCR 版 `VGHKS-bot-ocr.exe`。
2. 執行 EXE 開啟本機瀏覽器介面。院內功能需要醫院網路及有效帳號。勾選病人後可按「送至進階工具」，背景下載會優先讓出名額給看診操作。
3. 更新或切換版本前，從登入頁或側欄按「結束程式」，保留同層完整的 `VGHKS-bot-data/`。只關閉瀏覽器時程式仍在執行，重新執行 EXE 可再開介面。

眼科資料 ZIP 未加密，僅限在授權環境保管與匯入。資料目錄含病歷、附件及可攜式憑證與解密資訊，請留在授權環境。分析速度或重複查詢時，使用「爬蟲紀錄 → 效能分析 → 匯出效能 ZIP」。完整 DEBUG ZIP 可能包含病歷原文和附件。

## 文件

| 要做的事 | 指南 |
| --- | --- |
| 看診、轉送病人、白內障、PACS、資料庫與排錯 | [操作指南](docs/USER_GUIDE.md) · [匯出效能紀錄](docs/USER_GUIDE.md#效能紀錄) |
| 按類別下載整批眼科資料，在獨立資料庫測試 | [眼科資料打包](docs/USER_GUIDE.md#眼科資料打包) · [離線匯入](docs/USER_GUIDE.md#在測試機離線開啟) |
| 追加病人、查看下載與 OCR 進度、切換工具後核對結果 | [當日資料重用](docs/USER_GUIDE.md#追加病人和更新資料) · [進度與通知](docs/USER_GUIDE.md#進度與通知) |
| 查看時間軸、趨勢圖、核對注射與匯出病程 | [IVI 分析](docs/RETINA_ANALYSIS.md) · [舊版 ZIP 驗證](docs/RETINA_ANALYSIS.md#舊版-ivi-zip) |
| 對照眼壓、視力、藥物處方與視野影像 | [青光眼分析](docs/USER_GUIDE.md#青光眼分析) · [核對 OCT 與 VF](docs/USER_GUIDE.md#擷取及核對-octvf-數據) |
| 設定 Google 刀表、更新、協作及封存 | [刀表同步](docs/SHEET_SYNC.md) · [服務帳戶設定](docs/SHEET_SYNC.md#服務帳戶設定) |
| 新增進階工具、共用資料、接入排程與介面 | [進階工具開發指南](docs/ADVANCED_TOOLS.md) · [IVI 整合經驗](docs/ADVANCED_TOOLS.md#ivi-整合經驗) |
| 開發環境、測試資料管理、效能、打包與發布 | [開發指南](docs/DEVELOPMENT.md) · [測試與驗收](docs/DEVELOPMENT.md#測試與瀏覽器驗收) · [版本紀錄](CHANGELOG.md) |

## 開發與建置

專案根目錄的 `AGENTS.md` 定義 Codex 開工前的閱讀順序與驗收要求。完整建置需 Windows x64、Python 3.11、Git 與 Node.js 24。執行 `./build.ps1` 時會先[自動升版](docs/DEVELOPMENT.md#自動升版)，驗證通過後兩版成品位於 `dist/`。
