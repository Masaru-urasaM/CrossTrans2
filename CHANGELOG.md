# Changelog

All notable user-facing changes to **CrossTrans 2** are documented in this file.

## [2.0.2] - 2026-12-25

### Added
- **Retired models are dropped automatically:** when a provider answers that a model no longer exists or has been retired, and the same key then works with another model of that provider, CrossTrans stops trying that model with **Auto** and leaves it out of the model list in **Settings → API keys**. A key card set to a model its provider says is not available switches to **Auto**, and a notice tells you once; that translation still goes through, because CrossTrans then tries the provider's default models with the same key, even with model rotation off. The card's image and file results are cleared with the old model: if no other key has them, Screenshot OCR, image attachments and file reading stay off until you press **Test** on that card. Failures that are not about the model (network, rate limits, server errors, key or billing problems) never drop a model or change a card. A dropped model you type on a key card again is still tried, and it comes back if it answers.
- **A next step when a selection cannot be read:** the popup now offers **Translate clipboard text**, with its length and a preview of what would be sent, and **Screenshot Translate**. Text a password manager marked as private is never offered.

### Fixed
- **Quick Translate no longer closes Claude Code or interrupts terminal programs:** when a terminal program had no selection of its own, the three `Ctrl + C` presses used to read the selection could interrupt or quit it. Windows Terminal, Console windows, Git Bash, PuTTY, WezTerm and Alacritty no longer receive `Ctrl + C`: the first three get one `Ctrl + Insert`, the others no key.
- **Text an app copies by itself on selection is translated directly:** CrossTrans recognizes that the clipboard changed right after you selected text with the mouse in the same window and uses that text without sending a key. It notes only when the clipboard changed and in which window, never its content.
- **Replace is not offered for text from a terminal**, where it would have typed the translation into the command line.
- **Your clipboard is not overwritten by older content** when something new arrives on it while a selection is being read. The log of a failed capture now names the program and window class, never titles or text.
- **English and other language packs install reliably on fresh Windows PCs (#1):** CrossTrans now verifies HTTPS certificates through Windows' own certificate store (`truststore`) on every download and API call, so Windows fetches missing trusted root certificates automatically (such as LINDAT's HARICA root for English and other European language packs) and picks up newly trusted network certificates without restarting CrossTrans. When a certificate still cannot be verified, **Language packs** now reports a certificate problem instead of asking you to check your internet connection.
- **Language packs no longer need Python on your computer:** on a computer without Python, the first language pack you install downloads a private copy of Python for language packs (about 15 MB, once, from python.org, checked against a pinned checksum). A Python you already have is still used as before.
- **Vietnamese language pack splits words again:** a newer release of its tokenizer had made the pack fall back to splitting on spaces only. If you installed the Vietnamese pack before, remove it and install it again in **Settings → Language packs**.
- **Auto model choice no longer starts with retired models:** with a key's model left on **Auto**, CrossTrans tries the default models of the version you run and skips any the model catalogue no longer offers. Before, an installed copy could keep trying models a provider had retired (for example Anthropic's `claude-haiku-4-5` alias or SambaNova's Llama 3.3) before reaching a working one.

## [2.0.1] - 2026-11-28

### Fixed
- **Multi-Monitor Screenshot OCR (`Win + Alt + S`) & Window Placement:** Fixed overlay offset and crop misalignment on multi-monitor setups with displays positioned to the left of or above the primary monitor (negative desktop coordinates), ensuring the dimmed overlay, selection rectangle, cropped pixels, and active-monitor instruction/dimension chips align accurately across all displays.
- **Negative-Coordinate Popups & Dialogs:** Fixed negative-coordinate window positioning and shake animations in History, Update notices, API key drag previews, and Toast notifications on multi-monitor layouts.

### Changed
- **Refreshed Offline Model Catalog & Defaults:** Removed retired AI model IDs from the offline fallback lists, refreshed image-reading (vision) capability patterns for current model families, and updated offline default models for Anthropic and SambaNova while preserving compatibility with manually entered legacy model IDs.

## [2.0.0] - 2026-11-27

Initial public release of **CrossTrans 2** for Windows 10/11.

### Highlights
- **Universal Quick Translate (`Win + Alt + V/E/J/C`)**
  - Instant popup near your cursor with one-click **Copy**, **Replace** (with diff preview or immediate paste), **Dictionary**, custom re-translation instruction, **Linked Reading**, and **Open Translator**.
  - Resilient 4-step text capture pipeline designed for browsers, PDFs, Office apps (including Microsoft Excel cells and Formula Bar), and desktop editors, plus `Ctrl + C` fallback support.
  - Supports 104 languages and up to 4 custom additional language shortcuts.
- **Screenshot OCR & Translation (`Win + Alt + S`)**
  - Multi-monitor region capture overlay that extracts and translates on-screen text via vision-capable AI models.
- **Audio & Video Translation (`Win + Alt + A`)**
  - Live recording of **PC playback audio** (WASAPI loopback), **Microphone**, or **both** (up to 3 minutes), with optional hold-to-record mode and microphone noise reduction.
  - Upload audio or video files up to 30 minutes directly from the Audio panel or Translator window.
  - Supports **Two-step** (verbatim transcription + translation) and **One-step** direct translation modes, with configurable recording save policy.
- **Full Translator Workspace, Documents & Subtitles**
  - Side-by-side or stacked responsive layout with tone chips (*Formal*, *Casual*, *Concise*, *Natural*) and custom instructions.
  - Drag-and-drop translation for `.txt`, `.md`, `.docx`, `.pdf` (including scanned PDFs), `.srt` subtitles (timings preserved), and images.
  - Local searchable translation history (up to 200 entries) with language-pair filters and an option to pause saving.
- **Japanese & Language-Learning Tools**
  - Built-in **Furigana** ruby readings above Japanese kanji across the Translator, Quick Translate popup, History, and Dictionary.
  - **Interactive Dictionary** with clickable word chips, range selection, phrase builder, and structured entries (meaning, word type, pronunciation, synonyms, antonyms, examples).
  - On-demand **Language Packs** in **Settings → Language packs** for accurate word segmentation in Japanese, Chinese, Korean, Thai, and 20+ languages.
  - **Linked Reading** sentence-level hover highlighting between source text and translation.
- **14 AI Providers, Automatic Model Routing & Failover**
  - Supports Google Gemini, OpenAI, Anthropic Claude, DeepSeek, Groq, xAI, Mistral, Perplexity, Cerebras, SambaNova, Together, SiliconFlow, OpenRouter, and HuggingFace.
  - Drag-to-reorder primary & backup keys, live key testing, capability badges (*Reads images*, *Reads files*, *Reads audio*), and optional key/model rotation.
  - Automatic live model-catalog updates with multi-tier fallback so current provider models stay available online and offline.
- **Modern UI, Themes, Localization & Security**
  - **CrossTrans II Visual Identity:** Royal Sapphire Crest branding with crisp multi-DPI icons (16–256 px) across the application executable, installer, shortcuts, window title bars, and Windows system tray.
  - Light, Dark, Pastel, and *Follow Windows* themes, adjustable text scaling, high-DPI support, and **English / Japanese (日本語)** interface languages.
  - Per-user Windows DPAPI encryption for API keys and optional GitHub update tokens, with Windows Hello verification before displaying saved API keys.
  - Public GitHub Releases auto-update with SHA-256 verification and privacy-safe Diagnostics / bug report export.
