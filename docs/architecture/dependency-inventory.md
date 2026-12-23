# Dependency and license inventory, 2026-12-23

What is installed on the owner's Mac, from each package's own metadata. **An engineering reading, not legal advice.**
Versions in `requirements.txt` are minimums, not pins, so another install may differ.

## Outside Python
| Component | Version | License |
|---|---|---|
| whisper.cpp (Homebrew) | 1.9.6 | MIT |
| audio-cpp (third-party Homebrew tap) | 0.9.9 | Apache-2.0 |
| Whisper large-v3-turbo Q5 model | pinned by checksum | MIT |
| VoiceTut q8 voice model | pinned by checksum | labelled Apache-2.0; base weights CC-BY-NC, tokenizer under Boson terms: **non-commercial only** ([details](voice-identity.md)) |

## Python packages
68 installed. Only certifi (MPL 2.0) is file-level copyleft; none reports GPL or AGPL.

| Package | Version | License |
|---|---|---|
| altair | 6.3.0 | BSD License |
| annotated-doc | 0.0.5 | MIT |
| annotated-types | 0.8.0 | MIT |
| anyio | 4.16.0 | MIT |
| APScheduler | 3.11.3 | MIT License |
| attrs | 26.1.0 | MIT |
| beautifulsoup4 | 4.15.0 | MIT License |
| blinker | 1.9.0 | MIT License |
| certifi | 2026.10.23 | Mozilla Public License 2.0 (MPL 2.0) |
| cffi | 2.1.1 | MIT-0 |
| charset-normalizer | 3.5.2 | MIT |
| click | 8.5.1 | BSD-3-Clause |
| cryptography | 50.0.2 | Apache-2.0 OR BSD-3-Clause |
| ddgs | 9.16.1 | MIT |
| fastapi | 0.162.0 | MIT |
| Flask | 3.1.3 | BSD-3-Clause |
| greenlet | 3.5.6 | MIT AND PSF-2.0 |
| h11 | 0.16.0 | MIT License |
| httpcore | 1.0.9 | BSD-3-Clause |
| httptools | 0.9.0 | MIT |
| httpx | 0.28.1 | BSD License |
| idna | 3.20 | BSD-3-Clause |
| iniconfig | 2.3.1 | MIT |
| itsdangerous | 2.2.0 | BSD License |
| Jinja2 | 3.1.6 | BSD License |
| jsonschema | 4.26.0 | MIT |
| jsonschema-specifications | 2025.9.1 | MIT |
| lxml | 6.1.3 | BSD-3-Clause |
| MarkupSafe | 3.0.4 | BSD-3-Clause |
| narwhals | 2.28.0 | MIT |
| numpy | 2.5.4 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 |
| opentelemetry-api | 1.45.2 | Apache-2.0 |
| packaging | 26.3 | Apache-2.0 OR BSD-2-Clause |
| pandas | 3.1.1 | BSD-3-Clause |
| pillow | 13.0.0 | MIT-CMU |
| pip | 26.3 | MIT |
| playwright | 1.64.1 | Apache-2.0 |
| pluggy | 1.7.0 | MIT License |
| primp | 2.0.1 | MIT License |
| protobuf | 7.36.2 | 3-Clause BSD License |
| pyarrow | 26.0.1 | Apache-2.0 |
| pycparser | 3.12 | BSD-3-Clause |
| pydantic | 2.14.3 | MIT |
| pydantic_core | 2.50.4 | MIT |
| pydeck | 0.9.3 | Apache License 2.0 |
| pyee | 14.0.0 | MIT License |
| Pygments | 2.21.0 | BSD-2-Clause |
| pytest | 9.2.0 | MIT |
| python-dateutil | 4.0.0 | BSD-3-Clause |
| python-dotenv | 1.2.4 | BSD-3-Clause |
| python-multipart | 0.0.33 | Apache-2.0 |
| PyYAML | 6.0.3 | MIT License |
| referencing | 0.37.0 | MIT |
| requests | 2.34.2 | Apache Software License |
| rpds-py | 2026.9.1 | MIT |
| soupsieve | 4.0.1 | MIT |
| starlette | 1.10.0 | BSD-3-Clause |
| streamlit | 1.67.0 | Apache-2.0 |
| typing-inspection | 0.4.5 | MIT |
| typing_extensions | 4.16.0 | PSF-2.0 |
| tzdata | 2026.6 | Apache-2.0 |
| tzlocal | 5.4.5 | MIT |
| urllib3 | 2.8.0 | MIT |
| uvicorn | 0.54.0 | BSD-3-Clause |
| uvloop | 0.23.0 | Apache Software License |
| watchfiles | 1.3.0 | MIT License |
| websockets | 17.4 | BSD-3-Clause |
| Werkzeug | 3.1.9 | BSD-3-Clause |
