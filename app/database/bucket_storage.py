"""
Local Bucket Storage Manager (RUSTFS / Object Storage Style).
Organizes uploads, artifacts, and G-code packages into dedicated buckets:
  - storage/buckets/gerbers/<order_id>/
  - storage/buckets/thumbnails/<order_id>*.png
  - storage/buckets/gcode_packages/<job_id>/{gcode,leveled,svg,guides,manufacture_metadata.json}
  - storage/buckets/heightmaps/<heightmap_id>.json
  - storage/buckets/machine_configs/<machine_id>/<timestamp>_<filename>
"""
import hashlib
import json
import os
import re
import shutil
import time
import zipfile
from typing import Any, Dict, List, Optional, Tuple


class LocalBucketFS:
    def __init__(self, buckets_dir: str):
        self.buckets_dir = buckets_dir
        self.buckets = {
            "gerbers": os.path.join(buckets_dir, "gerbers"),
            "thumbnails": os.path.join(buckets_dir, "thumbnails"),
            "gcode_packages": os.path.join(buckets_dir, "gcode_packages"),
            "heightmaps": os.path.join(buckets_dir, "heightmaps"),
            "machine_configs": os.path.join(buckets_dir, "machine_configs"),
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
        for sub in ("gcode", "leveled", "svg", "guides"):
            os.makedirs(os.path.join(job_dir, sub), exist_ok=True)
        return job_dir

    def get_job_asset_path(self, job_id: str, subdir: str, filename: str) -> Optional[str]:
        base = os.path.abspath(os.path.join(self.buckets["gcode_packages"], job_id, subdir))
        target = os.path.abspath(os.path.join(base, filename))
        if not target.startswith(base):
            return None
        return target if os.path.isfile(target) else None

    @staticmethod
    def compute_text_sha256(text: str) -> str:
        """Return 16-char SHA-256 digest matching transform_gcode_with_heightmap source_sha256."""
        return hashlib.sha256((text or "").encode("utf-8", errors="replace")).hexdigest()[:16]

    @classmethod
    def compute_file_sha256(cls, filepath: Optional[str]) -> str:
        """Return 16-char SHA-256 digest of a UTF-8 text file, or '' if missing."""
        if not filepath or not os.path.isfile(filepath):
            return ""
        try:
            with open(filepath, "r", encoding="utf-8", errors="replace") as f:
                return cls.compute_text_sha256(f.read())
        except Exception:
            return ""

    def clear_leveled_gcodes(self, job_id: Optional[str]) -> int:
        """Remove all cached leveled G-code files and metadata for a job (e.g. after re-slicing)."""
        if not job_id:
            return 0
        leveled_dir = os.path.join(self.buckets["gcode_packages"], job_id, "leveled")
        if not os.path.isdir(leveled_dir):
            return 0
        removed = 0
        for fn in os.listdir(leveled_dir):
            fp = os.path.join(leveled_dir, fn)
            try:
                if os.path.isfile(fp) or os.path.islink(fp):
                    os.remove(fp)
                    removed += 1
                elif os.path.isdir(fp):
                    shutil.rmtree(fp, ignore_errors=True)
                    removed += 1
            except Exception:
                pass
        return removed

    def check_leveled_gcode_freshness(
        self,
        job_id: Optional[str],
        filename: str,
        hm_data: Optional[Dict[str, Any]] = None,
        flat_path: Optional[str] = None,
        level_params: Optional[Dict[str, Any]] = None,
    ) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """Validate whether cached `leveled/<filename>` matches current flat G-code and active heightmap."""
        safe_fn = os.path.basename((filename or "").strip())
        if not safe_fn:
            return False, "invalid_filename", None
        if job_id:
            leveled_dir = os.path.join(self.buckets["gcode_packages"], job_id, "leveled")
            if not flat_path:
                cand_flat = os.path.join(self.buckets["gcode_packages"], job_id, "gcode", safe_fn)
                if os.path.isfile(cand_flat):
                    flat_path = cand_flat
        else:
            leveled_dir = os.path.join(self.buckets["heightmaps"], "leveled_standalone")

        leveled_p = os.path.join(leveled_dir, safe_fn)
        meta_p = os.path.join(leveled_dir, f"{safe_fn}.hm_meta.json")
        if not os.path.isfile(leveled_p):
            return False, "missing_leveled_file", None

        meta: Optional[Dict[str, Any]] = None
        if os.path.isfile(meta_p):
            try:
                with open(meta_p, "r", encoding="utf-8") as mf:
                    loaded = json.load(mf)
                if isinstance(loaded, dict):
                    meta = loaded
            except Exception:
                meta = None
        if not isinstance(meta, dict):
            return False, "missing_meta", None

        if flat_path and os.path.isfile(flat_path):
            flat_sha = self.compute_file_sha256(flat_path)
            meta_sha = str(meta.get("source_sha256") or "").strip()
            if not meta_sha or meta_sha != flat_sha:
                return False, "source_gcode_changed", meta

        if isinstance(hm_data, dict):
            active_hm_id = str(hm_data.get("heightmap_id") or "").strip()
            meta_hm_id = str(meta.get("heightmap_id") or "").strip()
            if active_hm_id and meta_hm_id != active_hm_id:
                return False, "heightmap_id_mismatch", meta
            active_scanned = str(hm_data.get("scanned_at") or "").strip()
            meta_scanned = str(meta.get("heightmap_scanned_at") or meta.get("scanned_at") or "").strip()
            if active_scanned and meta_scanned != active_scanned:
                return False, "heightmap_scanned_at_mismatch", meta
            active_datum = str(hm_data.get("datum_mode") or "").strip()
            meta_datum = str(meta.get("datum_mode") or "").strip()
            if active_datum and meta_datum != active_datum:
                return False, "heightmap_datum_mismatch", meta

        if isinstance(level_params, dict):
            for pk in ("hm_high_spot_boost_mm", "hm_z_offset_mm"):
                if pk in level_params:
                    exp_v = round(float(level_params[pk]), 4)
                    meta_v = meta.get(pk)
                    if meta_v is None or abs(float(meta_v) - exp_v) > 1e-4:
                        return False, "level_params_changed", meta

        return True, "fresh", meta

    def save_leveled_gcode(
        self,
        job_id: Optional[str],
        filename: str,
        gcode_text: str,
        meta: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Persist heightmap-leveled G-code into the job's bucket `leveled/` folder (or global heightmaps bucket)."""
        safe_fn = os.path.basename((filename or "leveled.gcode").strip())
        if job_id:
            job_dir = self.create_job_package_dir(job_id)
            leveled_dir = os.path.join(job_dir, "leveled")
            bucket_url = f"/bucket/job/{job_id}/leveled/{safe_fn}"
            flat_p = os.path.join(job_dir, "gcode", safe_fn)
        else:
            leveled_dir = os.path.join(self.buckets["heightmaps"], "leveled_standalone")
            bucket_url = f"/bucket/heightmap/leveled_standalone/{safe_fn}"
            flat_p = ""
        os.makedirs(leveled_dir, exist_ok=True)
        dest_p = os.path.join(leveled_dir, safe_fn)
        with open(dest_p, "w", encoding="utf-8") as f:
            f.write(gcode_text)
        extra = dict(meta or {})
        if not extra.get("source_sha256") and flat_p and os.path.isfile(flat_p):
            extra["source_sha256"] = self.compute_file_sha256(flat_p)
        meta_obj = {
            "filename": safe_fn,
            "job_id": job_id or "",
            "bucket_url": bucket_url,
            "saved_at": time.strftime("%Y-%m-%dT%H:%M:%S+05:30"),
            **extra,
        }
        meta_p = os.path.join(leveled_dir, f"{safe_fn}.hm_meta.json")
        with open(meta_p, "w", encoding="utf-8") as mf:
            json.dump(meta_obj, mf, indent=2)
        return {"path": dest_p, "bucket_url": bucket_url, "meta": meta_obj}

    def list_leveled_gcodes(
        self,
        job_id: Optional[str],
        active_hm: Optional[Dict[str, Any]] = None,
        level_params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Dict[str, Any]]:
        """Return saved heightmap-leveled metadata keyed by G-code filename for a job."""
        if not job_id:
            return {}
        leveled_dir = os.path.join(self.buckets["gcode_packages"], job_id, "leveled")
        if not os.path.isdir(leveled_dir):
            return {}
        flat_dir = os.path.join(self.buckets["gcode_packages"], job_id, "gcode")
        out: Dict[str, Dict[str, Any]] = {}
        for fn in sorted(os.listdir(leveled_dir)):
            if fn.endswith(".hm_meta.json"):
                continue
            fp = os.path.join(leveled_dir, fn)
            if not os.path.isfile(fp):
                continue
            meta_p = os.path.join(leveled_dir, f"{fn}.hm_meta.json")
            meta: Dict[str, Any] = {
                "filename": fn,
                "bucket_url": f"/bucket/job/{job_id}/leveled/{fn}",
            }
            if os.path.isfile(meta_p):
                try:
                    with open(meta_p, "r", encoding="utf-8") as mf:
                        loaded = json.load(mf)
                    if isinstance(loaded, dict):
                        meta.update(loaded)
                except Exception:
                    pass
            flat_p = os.path.join(flat_dir, fn)
            is_fresh, reason, _ = self.check_leveled_gcode_freshness(
                job_id,
                fn,
                hm_data=active_hm,
                flat_path=flat_p if os.path.isfile(flat_p) else None,
                level_params=level_params,
            )
            meta["is_stale"] = not is_fresh
            meta["stale_reason"] = "" if is_fresh else reason
            out[fn] = meta
        return out

    def save_heightmap(
        self,
        hm_data: Dict[str, Any],
        hm_id: Optional[str] = None,
        machine_id: Optional[str] = None,
        job_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Store scanned/imported bed heightmap mesh in the dedicated `heightmaps` bucket."""
        hm_dir = self.buckets["heightmaps"]
        os.makedirs(hm_dir, exist_ok=True)
        mid = re.sub(r"[^A-Za-z0-9_-]", "", str(machine_id or hm_data.get("machine_id") or "MCH-0001")) or "MCH-0001"
        if not hm_id:
            hm_id = f"HM-{mid}-{time.strftime('%Y%m%d-%H%M%S')}"
        hm_id = re.sub(r"[^A-Za-z0-9_.-]", "", hm_id) or f"HM-{int(time.time())}"
        fname = hm_id if hm_id.endswith(".json") else f"{hm_id}.json"
        hm_clean_id = fname[:-5]
        enriched = dict(hm_data)
        enriched["heightmap_id"] = hm_clean_id
        enriched["machine_id"] = mid
        enriched["bucket_file"] = fname
        enriched["bucket_url"] = f"/bucket/heightmap/{fname}"
        if job_id:
            enriched["job_id"] = job_id

        dest_p = os.path.join(hm_dir, fname)
        with open(dest_p, "w", encoding="utf-8") as f:
            json.dump(enriched, f, indent=2)
        for alias in (f"latest_{mid}.json", "latest.json"):
            with open(os.path.join(hm_dir, alias), "w", encoding="utf-8") as af:
                json.dump(enriched, af, indent=2)
        if job_id:
            jdir = self.create_job_package_dir(job_id)
            with open(os.path.join(jdir, "guides", "bed_heightmap.json"), "w", encoding="utf-8") as jf:
                json.dump(enriched, jf, indent=2)
        return enriched

    def get_heightmap(
        self,
        hm_id: Optional[str] = None,
        machine_id: Optional[str] = None,
        job_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        hm_dir = self.buckets["heightmaps"]
        if hm_id:
            clean = os.path.basename(hm_id)
            if not clean.endswith(".json"):
                clean += ".json"
            explicit_p = os.path.join(hm_dir, clean)
            if os.path.isfile(explicit_p):
                try:
                    with open(explicit_p, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    if isinstance(data, dict):
                        return data
                except Exception:
                    pass

        mid = re.sub(r"[^A-Za-z0-9_-]", "", str(machine_id or "")) if machine_id else ""
        candidates: List[Tuple[int, str]] = []
        if job_id:
            candidates.append((2, os.path.join(self.buckets["gcode_packages"], job_id, "guides", "bed_heightmap.json")))
        if mid:
            candidates.append((1, os.path.join(hm_dir, f"latest_{mid}.json")))
        candidates.append((0, os.path.join(hm_dir, "latest.json")))

        best_key: Optional[Tuple[int, str, float, int]] = None
        best_data: Optional[Dict[str, Any]] = None
        for prio, cp in candidates:
            if not cp or not os.path.isfile(cp):
                continue
            try:
                with open(cp, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if not isinstance(data, dict):
                    continue
                data_mid = str(data.get("machine_id") or "").strip()
                mid_match = 1 if (not mid or not data_mid or data_mid == mid) else 0
                ts = str(data.get("activated_at") or data.get("scanned_at") or "")
                mtime = os.path.getmtime(cp)
                rank = (mid_match, ts, mtime, prio)
                if best_key is None or rank > best_key:
                    best_key = rank
                    best_data = data
            except Exception:
                pass
        return best_data

    def list_heightmaps(self, machine_id: Optional[str] = None) -> List[Dict[str, Any]]:
        hm_dir = self.buckets["heightmaps"]
        if not os.path.isdir(hm_dir):
            return []
        entries: List[Dict[str, Any]] = []
        for fn in os.listdir(hm_dir):
            if not fn.endswith(".json") or fn.startswith("latest"):
                continue
            fp = os.path.join(hm_dir, fn)
            if not os.path.isfile(fp):
                continue
            try:
                with open(fp, "r", encoding="utf-8") as f:
                    d = json.load(f)
                if not isinstance(d, dict):
                    continue
                entries.append({
                    "heightmap_id": d.get("heightmap_id") or fn[:-5],
                    "bucket_file": fn,
                    "bucket_url": d.get("bucket_url") or f"/bucket/heightmap/{fn}",
                    "scanned_at": d.get("scanned_at", ""),
                    "machine_id": d.get("machine_id", ""),
                    "machine_name": d.get("machine_name", ""),
                    "job_id": d.get("job_id", ""),
                    "half": d.get("half", "front"),
                    "nx": d.get("nx", 0),
                    "ny": d.get("ny", 0),
                    "probed_count": d.get("probed_count", 0),
                    "range_mm": d.get("range_mm", 0.0),
                    "min_z": d.get("min_z", 0.0),
                    "max_z": d.get("max_z", 0.0),
                    "probe_method": d.get("probe_method", ""),
                    "datum_mode": d.get("datum_mode", "mean"),
                    "double_tap": bool(d.get("double_tap", False)),
                    "transport_used": d.get("transport_used", ""),
                })
            except Exception:
                continue
        entries.sort(key=lambda x: (
            1 if (machine_id and x.get("machine_id") == machine_id) else 0,
            str(x.get("scanned_at") or ""),
            str(x.get("heightmap_id") or ""),
        ), reverse=True)
        return entries

    def delete_heightmap(self, hm_id: str) -> bool:
        hm_dir = self.buckets["heightmaps"]
        clean = os.path.basename(hm_id or "")
        if not clean:
            return False
        if not clean.endswith(".json"):
            clean += ".json"
        if clean.startswith("latest"):
            return False
        target = os.path.abspath(os.path.join(hm_dir, clean))
        if not target.startswith(os.path.abspath(hm_dir)) or not os.path.isfile(target):
            return False
        os.remove(target)
        return True

    def bundle_job_gcode_zip(self, job_id: str) -> Optional[str]:
        job_dir = os.path.join(self.buckets["gcode_packages"], job_id)
        if not os.path.isdir(job_dir):
            return None
        zip_path = os.path.join(self.buckets["gcode_packages"], f"{job_id}_gcode.zip")
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for sub in ("gcode", "leveled", "svg"):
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

    # ── Machine Configuration Backups Bucket ─────────────────────────────────

    def _machine_cfg_dir(self, machine_id: str) -> str:
        mid = re.sub(r"[^A-Za-z0-9_-]", "", str(machine_id or "MCH-0001")) or "MCH-0001"
        d = os.path.join(self.buckets["machine_configs"], mid)
        os.makedirs(d, exist_ok=True)
        return d

    def save_machine_config_backup(
        self,
        machine_id: str,
        filename: str,
        raw_text: str,
        meta: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Store an immutable timestamped raw config backup + metadata sidecar for a machine."""
        mid = re.sub(r"[^A-Za-z0-9_-]", "", str(machine_id or "MCH-0001")) or "MCH-0001"
        cfg_dir = self._machine_cfg_dir(mid)
        clean_orig = os.path.basename((filename or "config.yaml").strip()) or "config.yaml"
        clean_orig = re.sub(r"[^A-Za-z0-9._-]", "_", clean_orig)[:80]
        stamp = time.strftime("%Y%m%d_%H%M%S")
        backup_id = f"MCB-{stamp}"
        stored_name = f"{stamp}_{clean_orig}"
        cand_path = os.path.join(cfg_dir, stored_name)
        idx = 1
        while os.path.exists(cand_path):
            idx += 1
            backup_id = f"MCB-{stamp}_{idx}"
            stored_name = f"{stamp}_{idx}_{clean_orig}"
            cand_path = os.path.join(cfg_dir, stored_name)

        raw_bytes = (raw_text or "").encode("utf-8")
        with open(cand_path, "wb") as f:
            f.write(raw_bytes)

        digest = hashlib.sha256(raw_bytes).hexdigest()
        meta_obj = {
            "backup_id": backup_id,
            "machine_id": mid,
            "filename": clean_orig,
            "stored_name": stored_name,
            "format": str((meta or {}).get("format") or ""),
            "source": str((meta or {}).get("source") or "upload"),
            "size_bytes": len(raw_bytes),
            "sha256": digest,
            "sha256_short": digest[:12],
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S+05:30"),
            "bucket_url": f"/bucket/machine_config/{mid}/{stored_name}",
            "download_url": f"/bucket/machine_config/{mid}/{stored_name}?download=1",
            "parsed_summary": (meta or {}).get("parsed_summary") or "",
            "kinematics": (meta or {}).get("kinematics") or {},
            "work_area": (meta or {}).get("work_area") or {},
        }
        with open(os.path.join(cfg_dir, f"{stored_name}.meta.json"), "w", encoding="utf-8") as mf:
            json.dump(meta_obj, mf, indent=2)
        return meta_obj

    def list_machine_config_backups(self, machine_id: str) -> List[Dict[str, Any]]:
        mid = re.sub(r"[^A-Za-z0-9_-]", "", str(machine_id or "")) or "MCH-0001"
        cfg_dir = os.path.join(self.buckets["machine_configs"], mid)
        if not os.path.isdir(cfg_dir):
            return []
        out: List[Dict[str, Any]] = []
        for fn in sorted(os.listdir(cfg_dir), reverse=True):
            if fn.endswith(".meta.json"):
                continue
            fp = os.path.join(cfg_dir, fn)
            if not os.path.isfile(fp):
                continue
            mp = os.path.join(cfg_dir, f"{fn}.meta.json")
            entry: Dict[str, Any] = {
                "backup_id": fn,
                "machine_id": mid,
                "filename": fn,
                "stored_name": fn,
                "size_bytes": os.path.getsize(fp),
                "bucket_url": f"/bucket/machine_config/{mid}/{fn}",
                "download_url": f"/bucket/machine_config/{mid}/{fn}?download=1",
            }
            if os.path.isfile(mp):
                try:
                    with open(mp, "r", encoding="utf-8") as mf:
                        loaded = json.load(mf)
                    if isinstance(loaded, dict):
                        entry.update(loaded)
                except Exception:
                    pass
            out.append(entry)
        return out

    def get_machine_config_backup_path(self, machine_id: str, stored_name: str) -> Optional[str]:
        mid = re.sub(r"[^A-Za-z0-9_-]", "", str(machine_id or ""))
        if not mid:
            return None
        base = os.path.abspath(os.path.join(self.buckets["machine_configs"], mid))
        clean = os.path.basename(stored_name or "")
        target = os.path.abspath(os.path.join(base, clean))
        if not target.startswith(base) or clean.endswith(".meta.json"):
            return None
        return target if os.path.isfile(target) else None

    def read_machine_config_backup(self, machine_id: str, stored_name: str) -> Optional[str]:
        fp = self.get_machine_config_backup_path(machine_id, stored_name)
        if not fp:
            return None
        with open(fp, "r", encoding="utf-8", errors="replace") as f:
            return f.read()

    def delete_machine_config_backup(self, machine_id: str, stored_name: str) -> bool:
        fp = self.get_machine_config_backup_path(machine_id, stored_name)
        if not fp:
            return False
        os.remove(fp)
        mp = f"{fp}.meta.json"
        if os.path.isfile(mp):
            try:
                os.remove(mp)
            except Exception:
                pass
        return True

    def delete_machine_all_backups(self, machine_id: str):
        mid = re.sub(r"[^A-Za-z0-9_-]", "", str(machine_id or ""))
        if not mid:
            return
        d = os.path.join(self.buckets["machine_configs"], mid)
        if os.path.isdir(d):
            shutil.rmtree(d, ignore_errors=True)

    def count_machine_config_backups(self) -> int:
        root = self.buckets.get("machine_configs", "")
        if not root or not os.path.isdir(root):
            return 0
        total = 0
        for _, _, files in os.walk(root):
            for fn in files:
                if not fn.endswith(".meta.json"):
                    total += 1
        return total
