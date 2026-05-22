import os
import re
import json
import subprocess
import argparse


def make_clean_name(raw: str) -> str:
    # Lowercase, replace every run of non-alphanumeric characters (except -) with a single _,
    # then strip leading/trailing underscores and hyphens.
    return re.sub(r'[^a-z0-9\-]+', '_', raw.lower()).strip('_-')


def join_no_duplicates(parts: list) -> str:
    # Join cleaned name parts with _, skipping any word that would immediately
    # repeat the previous word (prevents "science_science_data" at boundaries).
    result = []
    for part in parts:
        for word in part.split('_'):
            if word and (not result or result[-1] != word):
                result.append(word)
    return '_'.join(result)


# Directory-based file formats: directories that should be treated as single files,
# not recursed into as groups (e.g. Lance, Zarr store their data in folder trees).
DIR_FILE_EXTENSIONS = {"lance", "zarr"}


def _is_dir_file(entry) -> bool:
    # Returns True if a directory entry is actually a directory-based file format.
    ext = os.path.splitext(entry.name)[1].lstrip(".").lower()
    return entry.is_dir() and ext in DIR_FILE_EXTENSIONS


def scan_directory(input_directory: str) -> dict:
    # Holds the final output: maps each directory's relative path to its metadata
    result = {}

    print(f"Scanning: {input_directory}", flush=True)

    def process_dir(current_path, ancestor_names, index_prefix, parent_group_index):
        # ancestor_names: list of cleaned names from the root down to current_path's parent
        # index_prefix: the index string to prepend when building indices at this level
        # parent_group_index: the group_index of the immediate parent dir ("" for top-level)
        try:
            all_entries = list(os.scandir(current_path))
        except PermissionError:
            print(f"  Skipping (permission denied): {current_path}", flush=True)
            return

        # Only recurse into true subdirectories — exclude directory-based file formats
        entries = sorted(
            [e for e in all_entries if e.is_dir() and not _is_dir_file(e)],
            key=lambda e: e.name,
        )

        for i, entry in enumerate(entries, 1):
            # Append a zero-padded two-digit counter to build a hierarchical index (e.g. "01", "0101", "010102")
            index_str = index_prefix + f"{i:02d}"

            # Normalize: lowercase, replace non-alphanumeric runs with _, strip edges
            clean_name = make_clean_name(entry.name)

            # Build the full ancestor chain including this directory's cleaned name
            current_parts = ancestor_names + [clean_name]

            sub_entries = list(os.scandir(entry.path))
            # Real subdirs exclude directory-based file formats (those count as files)
            sub_dirs = [e for e in sub_entries if e.is_dir() and not _is_dir_file(e)]
            files = sorted(
                os.path.relpath(e.path, input_directory)
                for e in sub_entries
                if e.is_file() or _is_dir_file(e)   # treat dir-file formats as files
            )
            is_leaf = len(sub_dirs) == 0

            # Leaf nodes join all ancestor names (deduplicating back-to-back repeated words).
            # Non-leaf nodes use only their own name since they are intermediate groupings.
            group_title = join_no_duplicates(current_parts) if is_leaf else clean_name

            rel_path = os.path.relpath(entry.path, input_directory)
            result[rel_path] = {
                "title": entry.name.title(),           # Human-readable display name (Title Case)
                "group_index": index_str,               # Hierarchical numeric index for ordering
                "group_title": group_title,             # Slug-style identifier used for grouping
                "parent_index": parent_group_index,     # group_index of the immediate parent dir ("" for top-level)
                "files": files,                         # Files directly inside this directory (not subdirs)
                "is_leaf": is_leaf,                     # True if this directory has no subdirectories
            }

            label = "leaf" if is_leaf else "group"
            print(f"  [{index_str}] {rel_path} ({label}, {len(files)} file(s))", flush=True)

            if not is_leaf:
                # Pass index_str as both the prefix and parent index for the next level
                process_dir(entry.path, current_parts, index_str, index_str)

    process_dir(input_directory, [], "", "")
    print(f"Scan complete: {len(result)} directories found.", flush=True)
    return result


def structure_to_records(structure: dict) -> list:
    # Converts the raw scan result into a flat list of editable record dicts.
    # All .gg fields are present so the JSON can be edited and fed back in.
    records = []
    for info in structure.values():
        records.append({
            "group_index":   info["group_index"],
            "group_name":    info["group_title"],
            "parent_index":  info["parent_index"] if info["parent_index"] else "0",
            "title":         info["title"].replace("-", " ").replace("_", " "),
            "group_pattern": "",
            "backup_flag":   "P",
            "data_access":   "B",
            "saved_path":    "",
            "web_path":      info["group_title"],
            "files":         info["files"],
        })
    return records


def write_json(records: list, dsid: str, base_dir: str):
    # Writes a JSON file containing the dsid, base_dir, ext_map, and all editable group records.
    # ext_map is pre-populated with built-in mappings and updated with user inputs on --qsub runs.
    print(f"Writing JSON: {dsid}.json", flush=True)
    payload = {"dsid": dsid, "base_dir": base_dir, "ext_map": dict(KNOWN_EXT_MAP), "groups": records}
    with open(f"{dsid}.json", "w") as f:
        json.dump(payload, f, indent=2)
    print(f"  Done: {dsid}.json", flush=True)


GRIB_EXTENSIONS = {"grb", "grib", "grb1", "grb2", "grib2"}

# Extensions with a fixed -df mapping
KNOWN_EXT_MAP = {
    "zarr": "Zarr",
    "txt":  "text",
}


def get_nc_format(full_path: str) -> str:
    # Runs ncdump -k to determine the NetCDF format of a file.
    # Returns 'hdf5nc4' for netcdf4, 'cfnetcdf' for all other valid types or on failure.
    try:
        result = subprocess.run(
            ["ncdump", "-k", full_path],
            capture_output=True, text=True, timeout=10,
        )
        if result.returncode == 0 and "netcdf4" in result.stdout.strip().lower():
            return "hdf5nc4"
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass
    return "cfnetcdf"


def get_grib_edition(full_path: str) -> str:
    # Uses ecCodes to read the GRIB edition number (1 or 2) from the file.
    # Uses ecCodes if available, then falls back to reading the GRIB header byte directly.
    # Returns 'GRIB1', 'GRIB2', or None if the edition cannot be determined.
    try:
        import eccodes
        with open(full_path, "rb") as f:
            msg_id = eccodes.codes_grib_new_from_file(f)
        if msg_id is not None:
            edition = eccodes.codes_get(msg_id, "edition")
            eccodes.codes_release(msg_id)
            return f"GRIB{edition}"
    except Exception:
        pass
    # Byte-level fallback: GRIB files start with b"GRIB"; edition number is at byte index 7
    try:
        with open(full_path, "rb") as f:
            header = f.read(8)
        if len(header) == 8 and header[:4] == b"GRIB" and header[7] in (1, 2):
            return f"GRIB{header[7]}"
    except Exception:
        pass
    return None  # caller will prompt for this specific file


# Extensions resolved by inspecting the file rather than by a fixed ext_map entry
INSPECTED_EXTENSIONS = {"nc"} | GRIB_EXTENSIONS


def resolve_df(ext: str, full_path: str) -> str | None:
    # Returns the -df value by inspecting the file (nc/grib) or looking up ext_map.
    # Returns None if the type cannot be determined and the caller should prompt the user.
    if ext == "nc":
        return get_nc_format(full_path)
    if ext in GRIB_EXTENSIONS:
        return get_grib_edition(full_path)  # may be None if file is unreadable
    if ext in KNOWN_EXT_MAP:
        return KNOWN_EXT_MAP[ext]
    return None


def write_bulk_archive(json_path: str):
    # Reads a <dsid>.json and writes a <dsid>_bulk_archive.qsub file.
    # Each file in each group gets one line:
    #   dsarch <dsid> aw -gi <group_index> -df <format> -lf <path/file>
    #
    # Resolution order per file:
    #   1. nc  → ncdump -k run on each file individually
    #   2. grib variants → ecCodes / byte-check run on each file individually;
    #                       if unreadable, user is prompted for that specific file
    #   3. everything else → ext_map lookup (built-ins + saved user answers);
    #                         new extensions prompt the user once and are saved for reuse
    with open(json_path) as f:
        payload = json.load(f)
    dsid = payload["dsid"]
    base_dir = payload.get("base_dir", "")
    ext_map = payload.get("ext_map", dict(KNOWN_EXT_MAP))

    def full(file_path):
        return os.path.join(base_dir, file_path) if base_dir else file_path

    # Pre-scan for unknown non-inspected extensions and prompt once per unique extension
    unknown_exts = {
        os.path.splitext(fp)[1].lstrip(".")
        for group in payload["groups"]
        for fp in group["files"]
        if os.path.splitext(fp)[1].lstrip(".") not in ext_map
        and os.path.splitext(fp)[1].lstrip(".") not in INSPECTED_EXTENSIONS
    }
    for ext in sorted(unknown_exts):
        df = input(f"Unknown extension '.{ext}' — enter -df value: ").strip()
        ext_map[ext] = df

    # Persist updated ext_map back to JSON so answers are reused on future runs
    payload["ext_map"] = ext_map
    with open(json_path, "w") as f:
        json.dump(payload, f, indent=2)

    output_path = f"{dsid}_bulk_archive.qsub"
    total_groups = len(payload["groups"])
    total_files = sum(len(g["files"]) for g in payload["groups"])
    print(f"Writing qsub: {output_path} ({total_groups} groups, {total_files} files)", flush=True)
    lines_written = 0
    with open(output_path, "w") as out:
        for group in payload["groups"]:
            if group["files"]:
                print(f"  Processing group [{group['group_index']}] {group['group_name']} ({len(group['files'])} file(s))", flush=True)
            for file_path in group["files"]:
                ext = os.path.splitext(file_path)[1].lstrip(".")
                df_value = resolve_df(ext, full(file_path))
                if df_value is None and ext in GRIB_EXTENSIONS:
                    # File inspection failed for this specific GRIB file — ask the user
                    df_value = input(f"Cannot determine GRIB edition for '{file_path}' — enter GRIB1 or GRIB2: ").strip()
                elif df_value is None:
                    df_value = ext_map.get(ext, ext)
                out.write(f"dsarch {dsid} aw -gi {group['group_index']} -df {df_value} -lf {file_path}\n")
                lines_written += 1
    print(f"Done: {output_path} ({lines_written} lines written)", flush=True)


def write_group_file_from_records(records: list, dsid: str):
    # Writes the .gg file from a list of record dicts (from a scan or loaded JSON).
    print(f"Writing group file: {dsid}.gg", flush=True)
    with open(f"{dsid}.gg", "w") as f:
        f.write(f"Dataset<=>{dsid}\n")
        f.write("GroupIndex<:>GroupName<:>ParentIndex<:>Title<:>GroupPattern<:>BackupFlag<:>DataAccess<:>SavedPath<:>WebPath<:>\n")
        for r in records:
            f.write(
                f"{r['group_index']}<:>"
                f"{r['group_name']}<:>"
                f"{r['parent_index']}<:>"
                f"{r['title']}<:>"
                f"{r['group_pattern']}<:>"
                f"{r['backup_flag']}<:>"
                f"{r['data_access']}<:>"
                f"{r['saved_path']}<:>"
                f"{r['web_path']}<:>\n"
            )


def main():
    parser = argparse.ArgumentParser(description="Scan a directory or regenerate a .gg file from a saved JSON.")
    parser.add_argument(
        "source",
        help="Directory to scan, or a <dsid>.json file to regenerate the .gg from",
    )
    parser.add_argument(
        "dsid",
        nargs="?",
        default=None,
        help="Dataset ID (required when source is a directory); output files will be <dsid>.json and <dsid>.gg",
    )
    parser.add_argument(
        "--qsub",
        action="store_true",
        help="Generate a <dsid>_bulk_archive.qsub file from a JSON source instead of regenerating the .gg",
    )

    args = parser.parse_args()

    if args.source.endswith(".json"):
        if args.qsub:
            write_bulk_archive(args.source)
        else:
            # Regenerate .gg from an existing JSON — no directory scan needed
            with open(args.source) as f:
                payload = json.load(f)
            dsid = payload["dsid"]
            records = payload["groups"]
            write_group_file_from_records(records, dsid)
            print(f"Regenerated {dsid}.gg from {args.source} ({len(records)} groups)")
    else:
        # Scan the directory, write both JSON and .gg
        if not args.dsid:
            parser.error("dsid is required when scanning a directory")
        structure = scan_directory(args.source)
        leaf_count = sum(1 for info in structure.values() if info["is_leaf"])
        records = structure_to_records(structure)
        base_dir = os.path.abspath(args.source)
        write_json(records, args.dsid, base_dir)
        write_group_file_from_records(records, args.dsid)
        print(f"Wrote {len(records)} groups to {args.dsid}.json and {args.dsid}.gg. {leaf_count} of those are the most nested.")


if __name__ == "__main__":
    main()
