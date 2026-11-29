"""
Local Bucket Storage Manager (RUSTFS / Object Storage Style).
Organizes uploads, artifacts, and G-code packages into dedicated buckets:
  - storage/buckets/gerbers/<order_id>/
  - storage/buckets/thumbnails/<order_id>*.png
  - storage/buckets/gcode_packages/<job_id>/{gcode,svg,guides,manufacture_metadata.json}
"""
import os
import shutil
import zipfile
from typing import List, Optional, Tuple


class LocalBucketFS:
    def __init__(self, buckets_dir: str):
        self.buckets_dir = buckets_dir
        self.buckets = {
            "gerbers": os.path.join(buckets_dir, "gerbers"),
            "thumbnails": os.path.join(buckets_dir, "thumbnails"),
            "gcode_packages": os.path.join(buckets_dir, "gcode_packages"),
        }
        for path in self.buckets.values():
            os.makedirs(path, exist_ok=True)

    def put_file(self, bucket: str, filename: str, content: bytes) -> str:
        if bucket not in self.buckets:
            raise ValueError(f"Unknown bucket: {bucket}")
        safe_name = os.path.basename(filename)
        dest_path = os.path.join(self.buckets[bucket], safe_name)
        with open(dest_path, "wb") as f:
            f.write(content)
        return safe_name

    def get_file_path(self, bucket: str, filename: str) -> Optional[str]:
        if bucket not in self.buckets:
            return None
        p = os.path.join(self.buckets[bucket], os.path.basename(filename))
        return p if os.path.isfile(p) else None

    def create_order_folder(self, order_id: str) -> str:
        order_dir = os.path.join(self.buckets["gerbers"], order_id)
        os.makedirs(order_dir, exist_ok=True)
        return order_dir

    def extract_zip_into_order(self, order_id: str, zip_bytes: bytes) -> Tuple[bool, str, List[str]]:
        order_dir = self.create_order_folder(order_id)
        temp_zip = os.path.join(order_dir, "_upload.zip")
        extracted_files: List[str] = []
        try:
            with open(temp_zip, "wb") as f:
                f.write(zip_bytes)
            with zipfile.ZipFile(temp_zip, "r") as zf:
                for member in zf.infolist():
                    target_path = os.path.abspath(os.path.join(order_dir, member.filename))
                    if not target_path.startswith(os.path.abspath(order_dir)):
                        return False, "Security violation: Zip-Slip path traversal detected.", []
                    zf.extract(member, order_dir)
                    if not member.is_dir():
                        extracted_files.append(os.path.relpath(target_path, order_dir))
            if os.path.exists(temp_zip):
                os.remove(temp_zip)
            return True, f"Extracted {len(extracted_files)} files.", extracted_files
        except Exception as e:
            return False, f"Failed extracting ZIP: {e}", []

    def bundle_order_gerbers_zip(self, order_id: str) -> Optional[str]:
        order_dir = os.path.join(self.buckets["gerbers"], order_id)
        if not os.path.isdir(order_dir):
            return None
        zip_path = os.path.join(self.buckets["gerbers"], f"{order_id}_gerbers.zip")
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for root, _, files in os.walk(order_dir):
                for fn in files:
                    fp = os.path.join(root, fn)
                    arcname = os.path.relpath(fp, order_dir)
                    zf.write(fp, arcname)
        return zip_path

    def create_job_package_dir(self, job_id: str) -> str:
        job_dir = os.path.join(self.buckets["gcode_packages"], job_id)
        for sub in ("gcode", "svg", "guides"):
            os.makedirs(os.path.join(job_dir, sub), exist_ok=True)
        return job_dir

    def get_job_asset_path(self, job_id: str, subdir: str, filename: str) -> Optional[str]:
        base = os.path.abspath(os.path.join(self.buckets["gcode_packages"], job_id, subdir))
        target = os.path.abspath(os.path.join(base, filename))
        if not target.startswith(base):
            return None
        return target if os.path.isfile(target) else None

    def bundle_job_gcode_zip(self, job_id: str) -> Optional[str]:
        job_dir = os.path.join(self.buckets["gcode_packages"], job_id)
        if not os.path.isdir(job_dir):
            return None
        zip_path = os.path.join(self.buckets["gcode_packages"], f"{job_id}_gcode.zip")
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for sub in ("gcode", "svg"):
                sdir = os.path.join(job_dir, sub)
                if os.path.isdir(sdir):
                    for root, _, files in os.walk(sdir):
                        for fn in files:
                            fp = os.path.join(root, fn)
                            zf.write(fp, os.path.relpath(fp, job_dir))
            meta_p = os.path.join(job_dir, "manufacture_metadata.json")
            if os.path.isfile(meta_p):
                zf.write(meta_p, "manufacture_metadata.json")
        return zip_path

    def delete_order_files(self, order_id: str):
        order_dir = os.path.join(self.buckets["gerbers"], order_id)
        if os.path.isdir(order_dir):
            shutil.rmtree(order_dir, ignore_errors=True)
        thumbs = self.buckets["thumbnails"]
        if os.path.isdir(thumbs):
            for fn in os.listdir(thumbs):
                if fn.startswith(order_id):
                    try:
                        os.remove(os.path.join(thumbs, fn))
                    except Exception:
                        pass
        zip_p = os.path.join(self.buckets["gerbers"], f"{order_id}_gerbers.zip")
        if os.path.exists(zip_p):
            os.remove(zip_p)

    def delete_job_files(self, job_id: str):
        job_dir = os.path.join(self.buckets["gcode_packages"], job_id)
        if os.path.isdir(job_dir):
            shutil.rmtree(job_dir, ignore_errors=True)
        zip_p = os.path.join(self.buckets["gcode_packages"], f"{job_id}_gcode.zip")
        if os.path.exists(zip_p):
            os.remove(zip_p)
