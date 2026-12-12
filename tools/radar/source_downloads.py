"""Atomic pinned public downloads with content-verified local cache entries."""

import csv
import hashlib
import io
import json
import os
import re
import shutil
import tarfile
import tempfile
import urllib.error
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

KAGGLE = "https://www.kaggle.com/api/v1/datasets/download/eoinamoore/historical-nba-data-and-player-box-scores"
GITHUB = "https://raw.githubusercontent.com/shufinskiy/nba_data"


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _validate(path: Path, name: str) -> None:
    if name.endswith(".csv"):
        with path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.reader(stream)
            header = next(reader, [])
            if "gameId" not in header or not next(reader, []):
                raise ValueError(f"Invalid/empty downloaded CSV {name}")
    else:
        with tarfile.open(path, "r:xz") as archive:
            members = [m for m in archive.getmembers() if m.isfile() and m.name.endswith(".csv")]
            if len(members) != 1:
                raise ValueError(f"Expected one matchup CSV in {name}")
            binary = archive.extractfile(members[0])
            if binary is None:
                raise ValueError("Missing matchup CSV")
            with io.TextIOWrapper(binary, encoding="utf-8-sig") as stream:
                reader = csv.reader(stream)
                game_key = "gameId" if name.startswith("cdnnba_") else "game_id"
                if game_key not in next(reader, []) or not next(reader, []):
                    raise ValueError(f"Invalid/empty downloaded game archive {name}")


def _fetch_one(directory: Path, name: str, url: str) -> None:
    target = directory / name
    manifest = directory / f"{name}.source.json"
    if target.is_file() and manifest.is_file():
        record = json.loads(manifest.read_text(encoding="utf-8"))
        if record.get("url") == url and record.get("sha256") == _digest(target):
            return
    fd, temporary = tempfile.mkstemp(prefix=f".{name}.", dir=directory)
    os.close(fd)
    path = Path(temporary)
    extracted = None
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "KnicksIQ-offline-radar/1.0"})
        try:
            response = urllib.request.urlopen(request, timeout=120)
        except urllib.error.HTTPError as exc:
            if exc.code == 404 and name.endswith(".tar.xz"):
                if target.exists():
                    raise ValueError(
                        f"Pinned archive unavailable but stale local file exists: {name}"
                    ) from exc
                return
            raise
        with response, path.open("wb") as output:
            expected_bytes = response.headers.get("Content-Length")
            shutil.copyfileobj(response, output, 1024 * 1024)
        if expected_bytes is not None and path.stat().st_size != int(expected_bytes):
            raise ValueError(f"Incomplete download {name}")
        if name.endswith(".csv") and zipfile.is_zipfile(path):
            fd, unpacked = tempfile.mkstemp(prefix=f".{name}.csv.", dir=directory)
            os.close(fd)
            extracted = Path(unpacked)
            with zipfile.ZipFile(path) as archive:
                members = [n for n in archive.namelist() if Path(n).name == name]
                if len(members) != 1:
                    raise ValueError(f"Download archive must contain {name} exactly once")
                with archive.open(members[0]) as source, extracted.open("wb") as output:
                    shutil.copyfileobj(source, output, 1024 * 1024)
            path.unlink()
            path = extracted
        _validate(path, name)
        record = dict(url=url, sha256=_digest(path), bytes=path.stat().st_size)
        path.replace(target)
        fd, metadata = tempfile.mkstemp(prefix=f".{name}.metadata.", dir=directory)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(record, stream, sort_keys=True)
            stream.write("\n")
        Path(metadata).replace(manifest)
    finally:
        path.unlink(missing_ok=True)
        if extracted is not None:
            extracted.unlink(missing_ok=True)


def fetch(directory: Path, seasons: list[str], version: int, revision: str) -> None:
    """Fetch each shared box CSV once and each requested season's matchup archives."""
    if not isinstance(version, int) or isinstance(version, bool) or version <= 0:
        raise ValueError("Kaggle dataset version must be a positive integer")
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("GitHub revision must be a full commit SHA")
    years = set()
    for season in seasons:
        if (
            not re.fullmatch(r"20\d{2}-\d{2}", season)
            or int(season[5:]) != (int(season[:4]) + 1) % 100
        ):
            raise ValueError(f"Invalid season {season!r}")
        years.add(int(season[:4]))
    directory.mkdir(parents=True, exist_ok=True)
    jobs = [
        (name, f"{KAGGLE}/{name}?datasetVersionNumber={version}")
        for name in ("Games.csv", "PlayerStatistics.csv", "TeamStatistics.csv")
    ]
    jobs.extend(
        (
            f"matchups{suffix}_{year}.tar.xz",
            f"{GITHUB}/{revision}/datasets/matchups{suffix}_{year}.tar.xz",
        )
        for year in sorted(years)
        for suffix in ("", "_po")
    )
    jobs.extend(
        (
            f"cdnnba{suffix}_{year}.tar.xz",
            f"{GITHUB}/{revision}/datasets/cdnnba{suffix}_{year}.tar.xz",
        )
        for year in sorted(years)
        for suffix in ("", "_po")
    )
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(_fetch_one, directory, name, url) for name, url in jobs]
        for future in futures:
            future.result()
