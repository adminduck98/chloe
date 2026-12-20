"""Скачать открытые данные OpenAssistant для локального обучения."""
import argparse
import hashlib
from pathlib import Path
import tempfile
import urllib.request


FILES = {
    "train.parquet": ("oasst1/data/train-00000-of-00001-b42a775f407cee45.parquet",
                      "bbfadf5ed1278ba2208c837fdcad865adf65f5df55d80abadab2745db13fcb5e"),
    "validation.parquet": ("oasst1/data/validation-00000-of-00001-134b8fd0c89408b6.parquet",
                           "24002597bb13a7edd42d92f773762f25e285f72c31a70449393d0ded1dc7b416"),
    "extra.parquet": ("oasst2/data/train-00000-of-00001-88ba0162028a73fc.parquet",
                      "9638227b41b0a4fb69afa5d5c4b52e3fb6abfd56c9870d81bae32c9981e769b1"),
}


def fetch(folder):
    folder.mkdir(parents=True, exist_ok=True)
    for filename, (remote, checksum) in FILES.items():
        dest = folder/filename
        if dest.exists():
            if hashlib.sha256(dest.read_bytes()).hexdigest() != checksum:
                raise ValueError(f"Другой файл уже существует: {dest}")
            continue
        url = "https://huggingface.co/datasets/OpenAssistant/" + remote.replace("/data/", "/resolve/main/data/")
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            path = Path(tmp)/filename
            digest = hashlib.sha256()
            with urllib.request.urlopen(url, timeout=120) as response, path.open("wb") as out:
                while chunk := response.read(1024*1024):
                    digest.update(chunk)
                    out.write(chunk)
            if digest.hexdigest() != checksum:
                raise ValueError(f"Не совпала контрольная сумма: {filename}")
            path.replace(dest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    fetch(parser.parse_args().folder)
