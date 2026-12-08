"""Upload local images referenced by a markdown post to Cloudflare R2 and
rewrite the links to the custom domain.

Usage:
    python scripts/up_pics_to_cloudflare_r2_storage.py source/_posts/essay/foo.md --prefix 2015
    python scripts/up_pics_to_cloudflare_r2_storage.py foo.md --dry-run

Every `![alt](path)` / `<img src="path">` whose path is a local file (absolute,
or relative to the markdown file) is uploaded as `<prefix>/<basename>` (images
that are not webp/gif/svg are converted to webp first), then the link is
replaced with `https://pic.yvonshong.com/<prefix>/<basename>`. Remote links
are left untouched.

All config comes from the repo's .env (git-ignored):
    Access_Key_ID, Secret_Access_Key  R2 API token
    R2_ACCOUNT_ID, R2_BUCKET_NAME     required
    R2_PUBLIC_DOMAIN                  optional, default https://pic.yvonshong.com
"""

import argparse
import io
import mimetypes
import os
import re
import sys

import boto3
from botocore.client import Config
from botocore.exceptions import ClientError
from dotenv import load_dotenv
from PIL import Image

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
load_dotenv(os.path.join(REPO_ROOT, ".env"))

R2_ACCOUNT_ID = os.getenv("R2_ACCOUNT_ID")
BUCKET_NAME = os.getenv("R2_BUCKET_NAME")
ACCESS_KEY_ID = os.getenv("Access_Key_ID") or os.getenv("AWS_ACCESS_KEY_ID")
SECRET_ACCESS_KEY = os.getenv("Secret_Access_Key") or os.getenv("AWS_SECRET_ACCESS_KEY")
PUBLIC_DOMAIN = os.getenv("R2_PUBLIC_DOMAIN", "https://pic.yvonshong.com").rstrip("/")

KEEP_FORMATS = (".webp", ".gif", ".svg")
IMAGE_LINK_RE = re.compile(r'(!\[[^\]]*\]\()([^)\s]+)(\s+"[^"]*")?(\))|(<img\b[^>]*?\bsrc=")([^"]+)(")')


def get_s3_client():
    if not all([R2_ACCOUNT_ID, BUCKET_NAME, ACCESS_KEY_ID, SECRET_ACCESS_KEY]):
        sys.exit("Missing R2_ACCOUNT_ID / R2_BUCKET_NAME / Access_Key_ID / Secret_Access_Key in .env")
    return boto3.client(
        "s3",
        endpoint_url=f"https://{R2_ACCOUNT_ID}.r2.cloudflarestorage.com",
        aws_access_key_id=ACCESS_KEY_ID,
        aws_secret_access_key=SECRET_ACCESS_KEY,
        config=Config(signature_version="s3v4"),
        region_name="auto",
    )


def object_exists(s3, key):
    try:
        s3.head_object(Bucket=BUCKET_NAME, Key=key)
        return True
    except ClientError as e:
        if e.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
            return False
        raise


def load_image_bytes(path, quality):
    """Return (bytes, ext). Non-webp raster images are converted to webp."""
    ext = os.path.splitext(path)[1].lower()
    if ext in KEEP_FORMATS:
        with open(path, "rb") as f:
            return f.read(), ext
    with Image.open(path) as img:
        if img.format == "WEBP":
            with open(path, "rb") as f:
                return f.read(), ".webp"
        if img.mode not in ("RGB", "RGBA"):
            img = img.convert("RGBA" if "transparency" in img.info else "RGB")
        buf = io.BytesIO()
        img.save(buf, format="WEBP", quality=quality, method=6)
        return buf.getvalue(), ".webp"


def resolve_local(link, md_dir):
    if re.match(r"^[a-z][a-z0-9+.-]*://", link, re.I) or link.startswith("data:"):
        return None
    path = link if os.path.isabs(link) else os.path.join(md_dir, link)
    return path if os.path.isfile(path) else None


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("markdown", help="markdown file whose local images should be uploaded")
    parser.add_argument("--prefix", default="", help="key prefix (folder) in the bucket, e.g. 2015")
    parser.add_argument("--quality", type=int, default=85, help="webp quality when converting")
    parser.add_argument("--overwrite", action="store_true", help="re-upload even if the key already exists")
    parser.add_argument("--dry-run", action="store_true", help="show what would happen, upload nothing")
    args = parser.parse_args()

    md_path = os.path.abspath(args.markdown)
    md_dir = os.path.dirname(md_path)
    with open(md_path, encoding="utf-8") as f:
        text = f.read()

    s3 = None if args.dry_run else get_s3_client()
    prefix = args.prefix.strip("/")
    uploaded = {}

    def replace(m):
        is_md = m.group(1) is not None
        link = m.group(2) if is_md else m.group(6)
        local = resolve_local(link, md_dir)
        if not local:
            return m.group(0)
        if local not in uploaded:
            data, ext = load_image_bytes(local, args.quality)
            base = os.path.splitext(os.path.basename(local))[0] + ext
            key = f"{prefix}/{base}" if prefix else base
            url = f"{PUBLIC_DOMAIN}/{key}"
            if args.dry_run:
                print(f"[dry-run] {local} -> {key} ({len(data) / 1024:.0f} KB)")
            elif not args.overwrite and object_exists(s3, key):
                print(f"[skip] {key} already exists")
            else:
                s3.put_object(
                    Bucket=BUCKET_NAME,
                    Key=key,
                    Body=data,
                    ContentType=mimetypes.types_map.get(ext, "image/webp"),
                    CacheControl="public, max-age=31536000, immutable",
                )
                print(f"[upload] {local} -> {key} ({len(data) / 1024:.0f} KB)")
            uploaded[local] = url
        url = uploaded[local]
        if is_md:
            return f"{m.group(1)}{url}{m.group(3) or ''}{m.group(4)}"
        return f"{m.group(5)}{url}{m.group(7)}"

    new_text = IMAGE_LINK_RE.sub(replace, text)

    if args.dry_run:
        print(f"{len(uploaded)} local image(s) found; markdown not modified.")
        return
    if new_text != text:
        with open(md_path, "w", encoding="utf-8") as f:
            f.write(new_text)
    print(f"Done: {len(uploaded)} image(s), links rewritten in {args.markdown}")


if __name__ == "__main__":
    main()
