"""Compare HTTP validators for the ported AIHOT files without downloading source code."""
from urllib.error import HTTPError
from urllib.request import Request, urlopen

REPOSITORY = "KKKKhazix/AIHOT"
BASE = "d1b852b85114c5ded6ddd472eeba29aeeb84ad56"
FILES = (
    "packages/backend/src/sources/rss.ts",
    "packages/backend/src/sources/dates.ts",
    "packages/backend/src/sources/listing-fetch.ts",
    "packages/backend/src/lib/http-fetch.ts",
    "packages/backend/src/lib/text.ts",
    "packages/backend/src/lib/url.ts",
)


def tag(version, path):
    url = f"https://raw.githubusercontent.com/{REPOSITORY}/{version}/{path}"
    try:
        with urlopen(Request(url, method="HEAD"), timeout=10) as response:
            etag = response.headers.get("ETag")
            if not etag:
                raise ValueError(f"{path} 缺少版本标记")
            return etag
    except HTTPError as error:
        if version == "HEAD" and error.code == 404:
            return None
        raise


def main():
    try:
        changed = [path for path in FILES if tag(BASE, path) != tag("HEAD", path)]
    except (OSError, ValueError) as error:
        raise SystemExit(f"检查失败，未修改本地解析器。{error}") from None
    if not changed:
        print("上游采集与解析相关文件的版本标记与移植基线一致。")
        return
    print("上游文件有变化，请核对后移植并运行测试。", *changed, sep="\n")
    print(f"https://github.com/{REPOSITORY}/compare/{BASE}...HEAD")


if __name__ == "__main__":
    main()
