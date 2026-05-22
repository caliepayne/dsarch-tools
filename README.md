# group_nested.py

A tool for scanning a nested directory structure and generating the files needed to archive a dataset using `dsarch`.

Given a directory of data, it produces:
- A **JSON file** with all group metadata and file listings (editable)
- A **`.gg` group definition file** used by the archive system
- A **`.qsub` bulk archive script** with one `dsarch` command per file

---

## Requirements

- Python 3.10+
- `ncdump` (part of NetCDF utilities) — for detecting NetCDF file types
- `eccodes` (optional) — for detecting GRIB edition; falls back to byte-level header check if not installed

Install NetCDF utilities on Linux:
```bash
sudo apt install netcdf-bin
```

Install ecCodes (optional):
```bash
pip install eccodes
```

---

## Quick Start

```bash
# Step 1 — scan your data directory and generate JSON + .gg
python group_nested.py /path/to/your/data d032789

# Step 2 — review or edit d032789.json if needed

# Step 3 — generate the bulk archive submission script
python group_nested.py d032789.json --qsub
```

---

## Commands

### Scan a directory
```bash
python group_nested.py <directory> <dsid>
```
- `<directory>` — path to the root of your dataset
- `<dsid>` — your dataset ID (e.g. `d032789`); used as the base name for all output files

Produces `<dsid>.json` and `<dsid>.gg`.

---

### Generate the bulk archive script
```bash
python group_nested.py <dsid>.json --qsub
```

Reads the JSON and produces `<dsid>_bulk_archive.qsub`.

For each file, the script determines the correct `-df` format value automatically:

| Extension | Detection method | `-df` value |
|---|---|---|
| `.nc` | `ncdump -k` run on each file | `hdf5nc4` or `cfnetcdf` |
| `.grb`, `.grib`, `.grb2`, etc. | ecCodes or header byte check | `GRIB1` or `GRIB2` |
| `.zarr` | Fixed | `Zarr` |
| `.txt` | Fixed | `text` |
| Anything else | Prompts you once | Whatever you type |

If a GRIB file cannot be read, you will be prompted for that specific file.
Unknown extension answers are saved to the JSON so you are never asked twice.

---

### Regenerate `.gg` from an edited JSON
```bash
python group_nested.py <dsid>.json
```

Use this after manually editing any fields in the JSON (titles, flags, paths, etc.).

---

## Output Files

| File | Description |
|---|---|
| `<dsid>.json` | Editable record of all groups and their files |
| `<dsid>.gg` | Group definition file (`<:>` delimited) for the archive system |
| `<dsid>_bulk_archive.qsub` | One `dsarch aw` command per file, ready to submit |

### `.gg` format
```
Dataset<=><dsid>
GroupIndex<:>GroupName<:>ParentIndex<:>Title<:>GroupPattern<:>BackupFlag<:>DataAccess<:>SavedPath<:>WebPath<:>
01<:>mygroup<:>0<:>My Group<:><:>P<:>B<:><:>mygroup<:>
```

### `.qsub` format
```
dsarch <dsid> aw -gi <group_index> -df <format> -lf <path/filename>
```

---

## How Groups Are Named

- Directory names are lowercased
- Spaces and special characters are replaced with `_`
- Hyphens (`-`) are preserved as-is
- Multiple `_` in a row are collapsed to one
- For the most deeply nested groups, all ancestor names are joined with `_`
- Duplicate consecutive words are removed (e.g. `climate_climate_data` → `climate_data`)

---

## Directory-Based File Formats

Some formats look like folders to the operating system but are really single files (they store data in an internal folder tree). The script recognizes these and treats them as files rather than groups:

- `.lance`
- `.zarr`

To add more formats, edit `DIR_FILE_EXTENSIONS` near the top of `group_nested.py`.

---

## Editing the JSON

The JSON is designed to be edited between scanning and generating the `.gg` or `.qsub`. Fields you may want to update per group:

| Field | Description |
|---|---|
| `title` | Human-readable display name |
| `group_name` | Slug used as the group identifier |
| `backup_flag` | Default `P` |
| `data_access` | Default `B` |
| `group_pattern` | Optional pattern string |
| `saved_path` | Local path (optional) |
| `web_path` | Web-accessible path |
| `ext_map` | Top-level field mapping file extensions to `-df` values |

After editing, run `python group_nested.py <dsid>.json` to regenerate the `.gg`.

---

## Inspecting the JSON from the Command Line

Requires [`jq`](https://stedolan.github.io/jq/) (`sudo apt install jq`).

```bash
# List all group names
jq '.groups[].group_name' d032789.json

# Show only groups that have files
jq '.groups[] | select(.files | length > 0) | .group_name' d032789.json

# Show the extension map
jq '.ext_map' d032789.json
```

---

## Progress Output

The script prints progress as it runs so you can follow along:

```
Scanning: /data/my_dataset
  [01] climate (group, 0 file(s))
  [0101] climate/historical (leaf, 42 file(s))
  [0102] climate/future (leaf, 18 file(s))
Scan complete: 3 directories found.
Writing JSON: d032789.json
  Done: d032789.json
Writing group file: d032789.gg
Wrote 3 groups to d032789.json and d032789.gg. 2 of those are the most nested.
```
