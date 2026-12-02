# DocScan

A **100% local, privacy-first, portable** personal document processor for scanned letters, invoices, tax notices, and contracts (German & English).

## Features
- **Automatic Folder Watcher & Drag-and-Drop Upload**: Monitors an inbox folder for new scanned PDFs (with file-write stability checks so partial scanner writes are never read early).
- **Local Searchable PDF OCR**: Runs `OCRmyPDF` + `Tesseract` (`deu+eng`) to embed a selectable text layer while auto-rotating and deskewing crooked scans and preserving existing digital text.
- **Strata LLM Extraction**: Connects over your local network to a [Strata](https://github.com/Niko1221/Strata) OpenAI-compatible inference server (configurable IP/hostname, port, optional API key, and automatic or explicit model selection via `/v1/models` & `/v1/chat/completions`).
- **Auto-Filing & Review Queue**:
  - High-confidence extractions are atomically written to `<Output>/<Category>/<Year>/<YYYY-MM-DD>_<Sender>_<Subject>.pdf` (fully customizable), and the original file is deleted from the inbox **only after** the destination PDF is verified on disk.
  - Low-confidence or incomplete extractions wait in a local **Review Queue** with a split-screen inline PDF preview, editable fields, live destination path preview, and **Re-run LLM** / **Approve & File** actions.
- **Zero-Install Portable Setup**: One `setup.bat` command downloads a standalone Python 3.12 runtime, pinned Python packages, portable Tesseract OCR binaries, and German/English language models directly into the project folder — **no admin rights, no system Python, and no system Tesseract required**.

---

## Prerequisites & Local LLM Requirements

- **OS**: Windows 10/11 (x64). No local Python, Tesseract, or admin privileges are required — `setup.bat` installs the local OCR and Python runtime automatically.
- **LLM Server (Installed Separately)**: `setup.bat` does **not** install Strata or download LLM weights. You need a running [Strata](https://github.com/Niko1221/Strata) instance (or any OpenAI-compatible local LLM server) reachable via `localhost` or your LAN:
  - **Required Endpoints**: `GET /v1/models` (connection test & automatic model selection) and `POST /v1/chat/completions` (optional `Authorization: Bearer` API key supported).
  - **Recommended Model**: An instruction-following model capable of understanding German & English documents and returning JSON, with at least an **8K token context window** (DocScan trims long documents to `12,000` characters by default, falls back gracefully if strict `json_schema` is unsupported, and strips `<think>...</think>` blocks from reasoning models).
  - **LAN / Firewall**: If Strata runs on another machine on your network, bind it to your LAN interface (`0.0.0.0`) and allow inbound access on its port (default `8080`), optionally secured with an API key.
  - **If Strata is temporarily offline**: DocScan still creates searchable PDFs via local OCR and holds documents safely in the **Review Queue** so you can click **Re-run LLM** once Strata is reachable again.

---

## Quick Start (Windows 10/11 x64)

1. **Download the repository** into any folder (e.g., `C:\Tools\DocScan`):
   ```powershell
   git clone https://github.com/werne78/docscan.git
   cd docscan
   ```
   *(If you use GitHub's **Download ZIP**, Windows may show a SmartScreen prompt on `.bat` files — click **More info → Run anyway**, or unblock the ZIP in File Properties before extracting.)*

2. **Run the one-time portable setup** (requires internet once, ~120 MB download, zero admin rights):
   ```powershell
   .\setup.bat
   ```
   This downloads and SHA-256-verifies everything into `runtime\`, `vendor\tesseract\`, and `tessdata\` inside the current folder. *(Re-run `.\setup.bat -Force` anytime to rebuild the runtime without touching your `config.json` or `data\`.)*

3. **Start DocScan**:
   ```powershell
   .\start.bat
   ```
   *(Pass `.\start.bat --no-browser` if you don't want the browser tab opened automatically.)*

4. **Configure Strata & Folders**:
   - Open `http://127.0.0.1:8765` → **Settings**.
   - Set your **Watch Folder**, **Output Root Folder**, **Strata Host / IP Address**, and **Strata Port** (default `8080`), then click **Test & Load Models** and **Save Settings**.

Once set up, the entire folder is **fully portable** — you can move or copy it to another Windows PC or USB drive and launch `start.bat` completely offline (only needing LAN access to your Strata server).

---

## Open-Source Licenses
DocScan itself is released under the [MIT License](LICENSE). All downloaded runtime components are open source with permissive or weak-copyleft licenses (no AGPL dependencies):
- **Python 3.12** (PSF-2.0), **SQLite** (Public Domain)
- **Tesseract OCR & `tessdata_fast`** (Apache-2.0)
- **FastAPI, Pydantic, Pillow, AnyIO** (MIT / MIT-CMU)
- **Uvicorn, Starlette, HTTPX, Watchdog, PyPDFium2, pdfminer.six** (BSD-3-Clause / Apache-2.0 / MIT)
- **OCRmyPDF, pikepdf** (MPL-2.0), **fpdf2, img2pdf** (LGPL-3.0)
