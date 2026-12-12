# CLAUDE.md — PPT Analyzer Project Memory

## 1. Project Goal & Owner
- **Owner:** Engineering student at VIT Chennai (`arindambhowmick897-ai` on GitHub), active hackathon participant.
- **Goal:** Build and publish a portfolio-ready **PowerPoint (`.pptx`) Analyzer** website to showcase on LinkedIn.
- **Core User Flow:** Any visitor uploads a `.pptx`, selects what the deck is for (plus optional time limit or custom rubric), and receives an objective **content + visual design audit** with annotated slide thumbnails, a downloadable PDF report, and a one-click **"Generate Prompt for Your AI"** output.

## 2. Hard Constraints (Non-Negotiable)
- **Zero external AI APIs:** Never use OpenAI, Anthropic, or Gemini APIs. All AI must run on self-hosted or fine-tuned open-weight models.
- **100% server-side inference:** Never ask visitors' browsers to download AI models (browser WebGPU downloads of ~400 MB–1 GB were explicitly rejected due to visitor drop-off).
- **Privacy-first (in-memory only):** Uploaded `.pptx` files are processed strictly in memory and never saved to persistent disk.
- **Zero cost, zero card, zero ₹1,000 prepay deposit:** Must stay publicly available 24/7 without hosting on the owner's laptop/GPU and without linking a credit card or paying a cloud deposit.
- **No proprietary data collection:** Use only open/public datasets and synthetic data generated offline with open models.

## 3. Hosting Architecture & Why We Chose It
- **Chosen Stack:** **Microsoft Azure for Students** (verified with VIT college email, no credit card required, $100/yr credit renewable annually while enrolled):
  - **Backend:** **Azure Container Apps** — always-free monthly allowance of **180,000 vCPU-seconds, 360,000 GiB-seconds, and 2 million requests** (~3,000–6,000 free PPT analyses/month on a 2 vCPU / 4 GiB container). Scales to zero when idle so it never burns through the $100 credit.
  - **Container Image:** **Azure Container Registry** (free Standard tier, 100 GB). Bake `all-MiniLM-L6-v2` and the 4-bit GGUF model directly into the Docker image so cold starts (~5–15s) don't re-download models from Hugging Face.
  - **Frontend:** **Azure Static Web Apps** (always-free 100 GB bandwidth) or **Cloudflare Pages**.
  - **Rule:** Do NOT deploy an always-on Azure VM (attached disks, static IPs, and egress quietly drain the $100 credit and cause a hard subscription shutoff if exhausted).
- **Why other hosts were rejected:**
  - *Hugging Face Spaces free tier:* Mid-2026 gated regular Gradio/Docker CPU Basic Spaces behind PRO ($9/mo); free ZeroGPU is limited to 5 min/day.
  - *Oracle Cloud Always Free:* Frequent ARM "out of capacity" errors, idle VM reclamation/shutdowns, and strict card checks.
  - *Google Cloud Run:* Strong free tier, but requires a billing account and often a ₹500–₹1,000 India prepay deposit / card.

## 4. Local Development Environment & Git Rules
- **Machine:** Windows 11 (`cmd.exe`), 16 GB RAM laptop, `uv` installed.
- **Python:** Always use **Python 3.12** (`uv venv --python 3.12`) and install `llama-cpp-python` from the prebuilt CPU wheel (`--only-binary=llama-cpp-python --extra-index-url https://abetlen.github.io/llama-cpp-python/whl/cpu`) to avoid Visual Studio C++ Build Tools.
- **GitHub Workflow:** Keep `arindambhowmick897-ai/ppt-analyzer` **Private** during development, then flip to **Public** right before the LinkedIn launch post (with MIT license, live link, and screenshots in `README.md`).
- **Strict `.gitignore`:** Never commit `.venv/`, `models/`, `*.gguf`, `*.pptx`, `.env`, `.env.*`, `__pycache__/`, or Azure credentials.

## 5. Technical Pipeline
### A. Purpose Profiles (6 modes)
- `hackathon` (Hackathon pitch), `college` (College/class), `viva` (Project review/viva), `investor` (Investor pitch), `research` (Research/conference), `custom` (free-text purpose or pasted grading rubric).
- Each profile adjusts `max_words_per_slide`, `min_font_pt`, `slides_per_min`, and `expected_sections`.

### B. Content & Structure Analysis (Phase 1)
- `python-pptx` extracts slide text, fonts, sizes, images, and element coordinates from `io.BytesIO`.
- Deterministic Python rules + `textstat` check word density, font size floors, readability, font-family consistency, and slide-count pacing.
- `sentence-transformers` (`all-MiniLM-L6-v2`) semantically matches slide text to expected sections or custom rubric criteria to flag missing/weak sections.

### C. Visual & Design Analysis (Phase 2)
- Render slides via **LibreOffice headless → PDF → PyMuPDF** images.
- Check: WCAG text-to-background contrast, k-means color palette, element alignment, font consistency & visual hierarchy, clutter/whitespace ratio, visual balance, blurry/low-DPI or stretched aspect-ratio images, and title-position consistency across slides.
- Draw **red bounding boxes** onto slide thumbnails around flagged problem areas.

### D. Self-Hosted AI Critique Layer (Phase 2)
- Convert deterministic metrics into compact structured facts per slide and feed into a 4-bit quantized GGUF model (**Qwen2.5-1.5B-Instruct** or **Qwen3-0.6B / Llama 3.2 1B**) via `llama.cpp` on server CPU.
- **UX rule:** Return the deterministic audit + red-boxed thumbnails immediately (~2–3s), then stream the Qwen coaching text underneath with automatic fallback to rule-based Top 5 fixes.
- Vision models (`SmolVLM` / `Qwen2.5-VL-3B`) are deferred unless GPU hosting is available later.

### E. Offline Fine-Tuning & Datasets (Kaggle / Colab Free GPUs Only — Never Deployed)
- **Teacher model:** `Qwen2.5-VL-7B` (run offline on Kaggle/Colab GPUs only—never installed locally or deployed to Azure).
- **Datasets:**
  - `SlideAudit` (`zhuohaouw/SlideAudit`): 2,400 slides labeled with 27 design flaw categories (verify license before use).
  - `Google UICrit`: expert UI design critiques (useful for critique phrasing/style).
  - `Zenodo10K` (`Forceless/Zenodo10K`): 10k+ licensed `.pptx` files (raw material for running our rule checks + teacher labeling).
  - `SlideVQA`: 2.6k slide decks for slide understanding.
  - `Devpost` (`twangodev/devpost-hacks`): hackathon winner labels (research-only license).
- **Training flow:** Run rule checks on Zenodo10K → generate synthetic critiques with `Qwen2.5-VL-7B` on Kaggle/Colab → LoRA fine-tune the 1B–1.5B student model with **Unsloth** → quantize to Q4_K_M GGUF → bake into Docker image.

## 6. Report Outputs
1. Overall score + per-criterion sub-scores
2. Missing or weak sections for the chosen profile
3. Slide-by-slide flags with red-boxed thumbnails (Phase 2)
4. Top 5 highest-impact fixes
5. Downloadable PDF report (Phase 2)
6. **"Generate Prompt for Your AI" button (Phase 1+):** Deterministic, zero-extra-compute prompt builder with one-click Copy. Compiles the audit into a 5-part ready-to-paste prompt for external AI agents (ChatGPT, Claude, Gemini, Copilot, Gamma):
   - Deck context & goal (profile, time limit, slide count, custom rubric)
   - Missing sections to add and where to place them
   - Deck-wide design rules (font consolidation, min font size, contrast/palette fixes, word cap)
   - Slide-by-slide current text + exact flags to fix
   - Clear output instructions (rewrite slide-by-slide copy + layout notes, or edit/regenerate `.pptx` directly)

## 7. Build Phases
- **Phase 1 (Current):** Git + `.gitignore`, `uv` Python 3.12 env, local models, FastAPI backend (`profiles.py`, `analyzer.py`, `prompt_builder.py`, `main.py`), Azure `Dockerfile`, and `pytest` smoke test.
- **Phase 2:** LibreOffice + PyMuPDF visual analyzer + red-box thumbnails + `llama.cpp` Qwen critique layer + PDF report export.
- **Phase 3:** Frontend web UI (upload, profile picker, live report, annotated thumbnails, one-click "Generate Prompt for Your AI", PDF download) + Azure Container Apps deployment + offline Unsloth LoRA fine-tuning.
