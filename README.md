# AIPack v3.12 OSS Clean

AIPack converts project folders, ZIP archives, or single files into split TXT packages that can be checked and restored losslessly.

It is designed for local AI handoff workflows where web-based AI tools cannot reliably accept large ZIP files, many small project files, or complex folder structures. AIPack turns the source package into a small set of TXT parts, adds an AI-readable project index, and provides a restore path back to the original files.

## What it does

* Converts project folders, ZIP archives, or single files into split TXT parts
* Checks TXT packages before restoration
* Restores valid AIPack TXT packages losslessly
* Generates an AI-readable project index for quick context understanding
* Generates a standalone restore kit for recipients
* Uses SHA-256 checks for TXT parts and restored payloads
* Runs locally, with no network access and no model calls

## Lossless scope

For ZIP archives and single files, AIPack restores the original file bytes from valid TXT packages.

For project folders, AIPack restores the captured file contents, filenames, and directory structure. By default, it may exclude common cache or build artifacts such as `__pycache__`, `.git`, `node_modules`, `build`, and `dist` when clean mode is enabled.

AIPack does not preserve all OS-level filesystem metadata, such as ACLs, file owners, alternate data streams, hardlink/symlink semantics, or access times.

## What it is not

AIPack is not:

* an encryption tool
* a compression replacement
* a full filesystem clone tool
* a secure secret-sharing format
* a cloud backup system

AIPack TXT packages are not encrypted. Anyone with the complete TXT parts can restore the original package. Do not use AIPack TXT packages for sensitive or private source code unless you trust the storage and transmission channel.

## GUI usage

```bash
python aipack_gui.py
```

On Windows, double-click:

```text
START_AIPACK_GUI.cmd
```

Basic workflow:

1. Select a project folder, ZIP archive, or single file.
2. Click **Generate TXT**.
3. Upload or share the files in `01_UPLOAD_THESE_TXT_ONLY`.
4. Use **Check TXT** and **Smart Restore** to verify and restore.

## CLI usage

Create TXT parts from a project folder:

```bash
python aipack.py texts my_project --max-texts 3 --clean --force
```

Check TXT parts:

```bash
python aipack.py check-texts my_project_AIPACK_TEXTS
```

Restore TXT parts:

```bash
python aipack.py restore-texts my_project_AIPACK_TEXTS --out restored_my_project --force
```

ZIP or single-file roundtrip:

```bash
python aipack.py texts app.zip --max-texts 3 --clean --force
python aipack.py restore-texts app_AIPACK_TEXTS --out restored_app.zip --force --no-extract
```

Self-test:

```bash
python aipack.py selftest --clean
```

## Recommended stable scope

Recommended normal self-use range:

```text
1-3000 files
10-300 MB source package size
```

Use with local verification:

```text
3000-10000 files
300 MB-1 GB source package size
```

Larger packages require additional stress testing and are not yet guaranteed stable.

The TXT part count defaults to 3 and can be increased as needed. The current hard part-count limit is 200.

## Typical use cases

* Passing a small or medium software project to an AI chat tool through TXT files
* Splitting a project snapshot into upload-friendly text parts
* Restoring a project from text-only transfer channels
* Sharing a ZIP or single file as TXT parts with integrity checks
* Giving recipients a standalone restore path without requiring the full AIPack application

## Safety note

AIPack is a local lossless TXT packaging tool. It does not encrypt the source package. Treat generated TXT parts as equivalent to the original project files.

## License

MIT
