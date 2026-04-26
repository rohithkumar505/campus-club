"""
Vercel build: mirror static/ to public/static so the CDN can serve /static/... (see Vercel Flask docs).
Run on deploy via buildCommand in vercel.json, or: python vercel_build.py
"""
import os
import shutil


def main() -> None:
    root = os.path.dirname(os.path.abspath(__file__))
    src = os.path.join(root, "static")
    if not os.path.isdir(src):
        print("vercel_build: no static/ folder, skipping")
        return
    dst = os.path.join(root, "public", "static")
    os.makedirs(os.path.join(root, "public"), exist_ok=True)
    if os.path.exists(dst):
        shutil.rmtree(dst)
    shutil.copytree(src, dst)
    print("vercel_build: copied static/ -> public/static/")


if __name__ == "__main__":
    main()
