"""Running commands and writing files."""
import subprocess


def run(*cmd, **kwargs):
    return subprocess.run([str(c) for c in cmd], **kwargs)


def output(*cmd):
    return run(*cmd, check=True, capture_output=True, text=True).stdout


def write_atomic(path, text):
    tmp = path.with_name(path.name + ".partial")
    tmp.write_text(text)
    tmp.replace(path)
