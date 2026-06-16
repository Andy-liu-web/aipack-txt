# AIPack v3.12 OSS Clean

AIPack converts a project folder, ZIP file, or single file into a small set of TXT parts that can be checked and restored later.

It is designed for local AI handoff workflows where many files are hard to upload directly.

## What it does

- Project folder -> a few TXT files -> restored project folder
- ZIP/file -> a few TXT files -> restored original ZIP/file bytes
- SHA-256 checks for each part and the whole archive
- AI-readable project index generated beside the TXT parts
- Standalone restore kit generated for recipients
- No network access and no model calls

## What it is not

- Not an encryption tool
- Not a compression replacement
- Not a filesystem clone tool
- Does not preserve all OS-level metadata such as ACLs, owners, ADS, symlink semantics, or access times

Anyone with the complete AIPack TXT parts can restore the original package.

## GUI usage

```bash
python aipack_gui.py
```

On Windows, double-click:

```text
START_AIPACK_GUI.cmd
```

Basic workflow:

1. Select a project folder, ZIP, or file.
2. Click **Generate TXT**.
3. Upload/share the files in `01_UPLOAD_THESE_TXT_ONLY`.
4. Use **Check TXT** and **Smart Restore** to verify and restore.

## CLI usage

```bash
python aipack.py texts my_project --max-texts 3 --clean --force
python aipack.py check-texts my_project_AIPACK_TEXTS
python aipack.py restore-texts my_project_AIPACK_TEXTS --out restored_my_project --force
```

ZIP/file roundtrip:

```bash
python aipack.py texts app.zip --max-texts 3 --clean --force
python aipack.py restore-texts app_AIPACK_TEXTS --out restored_app.zip --force --no-extract
```

Self-test:

```bash
python aipack.py selftest --clean
```

## Practical capacity

There is no hard-coded maximum file count. The default TXT part count is 3 and the hard part-count limit is 200. In practice, start with small and medium projects, then validate larger projects with `roundtrip` before sharing.

Recommended self-use range: 1-3000 files and 10-300 MB source package size.

## License

MIT.
