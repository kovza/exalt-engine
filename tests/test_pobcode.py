import base64
import zlib

import pytest

from exalt_engine import pobcode


def test_roundtrip():
    xml = "<PathOfBuilding2><Build level=\"90\"/></PathOfBuilding2>"
    code = pobcode.encode(xml)
    assert "+" not in code and "/" not in code
    assert pobcode.decode(code) == xml


def test_decode_tolerates_whitespace_padding_and_std_alphabet():
    xml = "<PathOfBuilding2>" + "x" * 500 + "</PathOfBuilding2>"
    std = base64.b64encode(zlib.compress(xml.encode())).decode().rstrip("=")
    assert pobcode.decode("  " + std[:10] + "\n" + std[10:] + " ") == xml


def test_sample_code_decodes():
    from pathlib import Path

    code = (Path(__file__).parents[1] / "examples" / "sample-pob-code.txt").read_text()
    assert pobcode.decode(code).lstrip().startswith("<?xml")


@pytest.mark.parametrize("bad", ["", "!!!!", base64.urlsafe_b64encode(b"not zlib").decode()])
def test_decode_rejects_garbage(bad):
    with pytest.raises(pobcode.PobCodeError):
        pobcode.decode(bad)


def test_decode_rejects_zip_bomb():
    bomb = base64.urlsafe_b64encode(zlib.compress(b"a" * (pobcode.MAX_XML_BYTES + 10))).decode()
    with pytest.raises(pobcode.PobCodeError):
        pobcode.decode(bomb)


def test_decode_rejects_truncated():
    code = pobcode.encode("<PathOfBuilding2>" + "abc" * 300 + "</PathOfBuilding2>")
    with pytest.raises(pobcode.PobCodeError):
        pobcode.decode(code[: len(code) // 2])
