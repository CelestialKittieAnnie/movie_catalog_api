"""Shared video processing, HTTP Byte-Range streaming, and document/book/comic extraction helpers."""

import html as html_lib
import json
import mimetypes
import os
import posixpath
import re
import shutil
import subprocess
import tarfile
import tempfile
import urllib.parse
import uuid
import xml.etree.ElementTree as ET
import zipfile
from flask import Response, jsonify, make_response
from werkzeug.utils import secure_filename

import db as db_mod


ALLOWED_VIDEO_EXTENSIONS = {
    ".mp4", ".m4v", ".mov", ".mkv", ".webm", ".ogv", ".ogg", ".avi",
    ".wmv", ".flv", ".ts", ".mts", ".m2ts", ".mpg", ".mpeg", ".3gp",
    ".3g2", ".vob", ".divx", ".f4v", ".asf", ".rmvb", ".rm",
}

VIDEO_MIMETYPES = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".webm": "video/webm",
    ".ogv": "video/ogg",
    ".ogg": "video/ogg",
    ".mov": "video/quicktime",
    ".mkv": "video/x-matroska",
    ".avi": "video/x-msvideo",
}

ALLOWED_COMIC_EXTENSIONS = {
    ".cbz", ".cbr", ".cnr", ".cb7", ".cbt", ".pdf", ".epub", ".zip", ".rar", ".7z", ".tar",
}
ALLOWED_BOOK_EXTENSIONS = {
    ".cbz", ".cbr", ".cnr", ".cb7", ".cbt", ".pdf", ".epub", ".zip", ".rar", ".7z", ".tar",
    ".txt", ".md", ".markdown",
    ".rtf", ".doc", ".docx", ".odt",
    ".html", ".htm", ".fb2",
}

PAGE_IMAGE_EXTENSIONS = {
    ".jpg", ".jpeg", ".jpe", ".jfif", ".png", ".webp", ".gif", ".avif", ".bmp", ".tif", ".tiff", ".jp2", ".heic", ".heif",
}
CONVERT_TO_JPG_EXTENSIONS = {".bmp", ".tif", ".tiff", ".jp2", ".heic", ".heif"}
TEXTUTIL_EXTENSIONS = {".rtf", ".doc", ".docx", ".odt", ".html", ".htm"}

_AAC_AT_AVAILABLE = None

_PDF_RENDER_SWIFT = r"""
import Foundation
import AppKit
import PDFKit

let pdfURL = URL(fileURLWithPath: CommandLine.arguments[1])
let outDir = URL(fileURLWithPath: CommandLine.arguments[2])

guard let doc = PDFDocument(url: pdfURL), doc.pageCount > 0 else {
    fputs("Failed to open PDF document\n", stderr)
    exit(1)
}

for i in 0..<doc.pageCount {
    autoreleasepool {
        guard let page = doc.page(at: i) else { return }
        var rect = page.bounds(for: .cropBox)
        if rect.width <= 1 || rect.height <= 1 {
            rect = page.bounds(for: .mediaBox)
        }
        let scale = min(2.0, 1800.0 / max(rect.height, 1.0))
        let w = max(1, Int((rect.width * scale).rounded()))
        let h = max(1, Int((rect.height * scale).rounded()))

        guard let rep = NSBitmapImageRep(
            bitmapDataPlanes: nil,
            pixelsWide: w,
            pixelsHigh: h,
            bitsPerSample: 8,
            samplesPerPixel: 4,
            hasAlpha: true,
            isPlanar: false,
            colorSpaceName: .deviceRGB,
            bytesPerRow: 0,
            bitsPerPixel: 0
        ), let gfx = NSGraphicsContext(bitmapImageRep: rep) else {
            return
        }

        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = gfx
        let cg = gfx.cgContext
        cg.setFillColor(red: 1.0, green: 1.0, blue: 1.0, alpha: 1.0)
        cg.fill(CGRect(x: 0, y: 0, width: w, height: h))
        cg.scaleBy(x: scale, y: scale)
        cg.translateBy(x: -rect.origin.x, y: -rect.origin.y)
        page.draw(with: .cropBox, to: cg)
        NSGraphicsContext.restoreGraphicsState()

        if let jpegData = rep.representation(using: .jpeg, properties: [.compressionFactor: 0.88]) {
            let fileURL = outDir.appendingPathComponent(String(format: "page_%04d.jpg", i + 1))
            try? jpegData.write(to: fileURL)
        }
    }
}
"""


def _which_bin(name):
    return shutil.which(name)


def has_aac_at(ffmpeg):
    """Return True if ffmpeg supports macOS AudioToolbox AAC encoding."""
    global _AAC_AT_AVAILABLE
    if _AAC_AT_AVAILABLE is not None:
        return _AAC_AT_AVAILABLE
    try:
        out = subprocess.run([ffmpeg, "-encoders"], capture_output=True, text=True, timeout=10).stdout
        _AAC_AT_AVAILABLE = "aac_at" in out
    except Exception:
        _AAC_AT_AVAILABLE = False
    return _AAC_AT_AVAILABLE


def probe_video(path):
    """Return (duration_seconds, has_video, vcodec, acodec, achannels) using ffprobe if available."""
    ffprobe = _which_bin("ffprobe")
    if not ffprobe:
        return None, False, None, None, None
    try:
        proc = subprocess.run(
            [
                ffprobe,
                "-v", "quiet",
                "-print_format", "json",
                "-show_format",
                "-show_streams",
                path,
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if proc.returncode != 0 or not proc.stdout:
            return None, False, None, None, None
        info = json.loads(proc.stdout)
        dur = None
        fmt_dur = (info.get("format") or {}).get("duration")
        if fmt_dur is not None:
            try:
                dur = round(float(fmt_dur), 2)
            except (TypeError, ValueError):
                dur = None
        vcodec = None
        acodec = None
        achannels = None
        has_video = False
        for stream in info.get("streams") or []:
            ctype = stream.get("codec_type")
            if ctype == "video" and not has_video:
                has_video = True
                vcodec = (stream.get("codec_name") or "").lower()
            elif ctype == "audio" and acodec is None:
                acodec = (stream.get("codec_name") or "").lower()
                achannels = stream.get("channels")
        return dur, has_video, vcodec, acodec, achannels
    except Exception:
        return None, False, None, None, None


def audio_encode_args(ffmpeg, acodec, achannels):
    """Preserve compatible stereo AAC/MP3 audio losslessly; use CoreAudio aac_at otherwise."""
    if acodec is None:
        return ["-an"]
    if (acodec == "aac" and (achannels or 2) <= 2) or acodec == "mp3":
        return ["-c:a", "copy"]
    if has_aac_at(ffmpeg):
        return ["-c:a", "aac_at", "-b:a", "192k", "-ac", "2", "-ar", "48000"]
    return ["-c:a", "aac", "-b:a", "192k", "-ac", "2"]


def raw_mp4_needs_remux(path):
    """Return True if an H.264/AAC MP4 has CoreAudio editlist remainder or non-faststart layout."""
    afinfo = _which_bin("afinfo")
    if not afinfo:
        return False
    try:
        out = subprocess.run([afinfo, path], capture_output=True, text=True, timeout=15).stdout
        if not out:
            return False
        if "not optimized" in out:
            return True
        if "remainder =" in out and "0 remainder =" not in out:
            return True
    except Exception:
        return False
    return False


def ensure_browser_playable(raw_path, ext, vcodec, acodec, achannels=None):
    """Ensure uploaded video & audio play cleanly in browsers while keeping raw original."""
    audio_native = acodec is None or (acodec == "aac" and (achannels or 2) <= 2) or acodec == "mp3"
    if ext in (".mp4", ".m4v") and vcodec == "h264" and audio_native and not raw_mp4_needs_remux(raw_path):
        return raw_path
    if ext == ".webm" and vcodec in ("vp8", "vp9", "av1") and acodec in (None, "vorbis", "opus"):
        return raw_path
    if ext in (".ogv", ".ogg") and vcodec == "theora":
        return raw_path

    if vcodec is None and ext in (".mp4", ".m4v", ".webm", ".ogv"):
        return raw_path

    ffmpeg = _which_bin("ffmpeg")
    if not ffmpeg:
        return raw_path

    stem, _ = os.path.splitext(raw_path)
    playable_path = f"{stem}_playable.mp4"

    video_args = ["-c:v", "copy"] if vcodec == "h264" else [
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p"
    ]
    audio_args = audio_encode_args(ffmpeg, acodec, achannels)
    cmd = [
        ffmpeg, "-y", "-i", raw_path,
        "-map", "0:v:0", "-map", "0:a:0?",
        *video_args,
        *audio_args,
        "-use_editlist", "0",
        "-movflags", "+faststart",
        playable_path,
    ]

    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
        if res.returncode == 0 and os.path.exists(playable_path) and os.path.getsize(playable_path) > 0:
            return playable_path
    except Exception:
        pass
    if os.path.exists(playable_path):
        try:
            os.remove(playable_path)
        except OSError:
            pass
    return raw_path


def process_uploaded_video(uploaded, video_dir, videos_root):
    """Save uploaded video in video_dir, ensure browser-playable audio/video, return metadata or error."""
    if uploaded is None or not uploaded.filename:
        return None, "No video file provided."

    safe_name = secure_filename(uploaded.filename)
    if not safe_name:
        return None, "Invalid filename."

    _, ext = os.path.splitext(safe_name)
    ext_lower = ext.lower()
    mime = (uploaded.mimetype or "").lower()

    os.makedirs(video_dir, exist_ok=True)
    raw_filename = f"{uuid.uuid4().hex[:12]}_{safe_name}"
    raw_path = os.path.join(video_dir, raw_filename)
    uploaded.save(raw_path)

    dur, has_video, vcodec, acodec, achannels = probe_video(raw_path)
    ext_ok = ext_lower in ALLOWED_VIDEO_EXTENSIONS
    mime_ok = mime.startswith("video/")
    if not (has_video or ext_ok or mime_ok):
        try:
            os.remove(raw_path)
        except OSError:
            pass
        return None, "Uploaded file does not appear to be a video."

    playable_path = ensure_browser_playable(raw_path, ext_lower, vcodec, acodec, achannels)
    if dur is None and playable_path != raw_path:
        dur, _, _, _, _ = probe_video(playable_path)

    rel_playable = os.path.relpath(playable_path, videos_root).replace(os.sep, "/")
    rel_original = os.path.relpath(raw_path, db_mod.BASE_DIR).replace(os.sep, "/")
    return {
        "video_url": f"/videos/{rel_playable}",
        "original_video_path": rel_original,
        "duration_seconds": dur,
    }, None


def serve_range_file(candidate, range_header=None, chunk_size=512 * 1024):
    """Build a Flask Response supporting HTTP Byte-Range (206 Partial Content)."""
    file_size = os.path.getsize(candidate)
    _, ext = os.path.splitext(candidate)
    mime = VIDEO_MIMETYPES.get(ext.lower()) or mimetypes.guess_type(candidate)[0] or "application/octet-stream"

    def _stream_slice(start_pos, byte_count):
        with open(candidate, "rb") as fh:
            fh.seek(start_pos)
            remaining = byte_count
            while remaining > 0:
                data = fh.read(min(chunk_size, remaining))
                if not data:
                    break
                remaining -= len(data)
                yield data

    if range_header:
        match = re.match(r"bytes=(\d*)-(\d*)", range_header.strip())
        if not match or file_size == 0:
            resp = make_response("", 416)
            resp.headers["Content-Range"] = f"bytes */{file_size}"
            return resp

        start_s, end_s = match.group(1), match.group(2)
        if start_s == "" and end_s == "":
            resp = make_response("", 416)
            resp.headers["Content-Range"] = f"bytes */{file_size}"
            return resp
        if start_s == "":
            suffix = int(end_s)
            start = max(0, file_size - suffix)
            end = file_size - 1
        else:
            start = int(start_s)
            end = int(end_s) if end_s else file_size - 1
            end = min(end, file_size - 1)

        if start >= file_size or start > end:
            resp = make_response("", 416)
            resp.headers["Content-Range"] = f"bytes */{file_size}"
            return resp

        length = end - start + 1
        resp = Response(_stream_slice(start, length), status=206, mimetype=mime, direct_passthrough=True)
        resp.headers["Content-Range"] = f"bytes {start}-{end}/{file_size}"
        resp.headers["Accept-Ranges"] = "bytes"
        resp.headers["Content-Length"] = str(length)
        return resp

    resp = Response(_stream_slice(0, file_size), status=200, mimetype=mime, direct_passthrough=True)
    resp.headers["Accept-Ranges"] = "bytes"
    resp.headers["Content-Length"] = str(file_size)
    return resp


def natural_key(s):
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", s)]


def is_valid_image_entry(path_str):
    norm = path_str.replace("\\", "/")
    if norm.endswith("/"):
        return False
    base = posixpath.basename(norm)
    if not base or base.startswith(".") or base.lower() == "thumbs.db":
        return False
    if "__MACOSX" in norm.split("/"):
        return False
    _, ext = posixpath.splitext(base)
    return ext.lower() in PAGE_IMAGE_EXTENSIONS


def store_image_page(data_bytes, src_ext, pages_dir, page_num, url_prefix):
    """Write a page image to pages_dir, converting BMP/TIFF to JPEG if needed."""
    ext_lower = src_ext.lower()
    if ext_lower in CONVERT_TO_JPG_EXTENSIONS and shutil.which("sips"):
        tmp_src = os.path.join(pages_dir, f"_tmp_{page_num}{ext_lower}")
        dest_name = f"page_{page_num:04d}.jpg"
        dest_path = os.path.join(pages_dir, dest_name)
        with open(tmp_src, "wb") as fh:
            fh.write(data_bytes)
        try:
            subprocess.run(["sips", "-s", "format", "jpeg", tmp_src, "--out", dest_path], capture_output=True, check=True)
        finally:
            if os.path.exists(tmp_src):
                os.remove(tmp_src)
    else:
        dest_name = f"page_{page_num:04d}{ext_lower}"
        dest_path = os.path.join(pages_dir, dest_name)
        with open(dest_path, "wb") as fh:
            fh.write(data_bytes)
    prefix = url_prefix.rstrip("/")
    return {"type": "image", "url": f"{prefix}/{dest_name}"}, dest_path


def safe_upload_filename(raw_filename, fallback_stem="file"):
    """Sanitize uploaded filename while preserving its original extension (including Unicode stems)."""
    if not raw_filename:
        return ""
    _, orig_ext = os.path.splitext(str(raw_filename))
    orig_ext_clean = re.sub(r"[^a-zA-Z0-9.]", "", orig_ext).lower()
    safe_name = secure_filename(raw_filename)
    if safe_name and os.path.splitext(safe_name)[1]:
        return safe_name
    if orig_ext_clean.startswith(".") and len(orig_ext_clean) > 1:
        stem = safe_name if (safe_name and safe_name != orig_ext_clean.lstrip(".")) else fallback_stem
        return f"{stem}{orig_ext_clean}"
    return safe_name or fallback_stem


def is_known_document_signature(path):
    """Return True if file begins with PDF, ZIP, RAR, 7z, or TAR archive signatures."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(16)
    except OSError:
        return False
    if head.startswith(b"%PDF-") or head.startswith((b"Rar!\x1a\x07", b"RE~^", b"7z\xbc\xaf'\x1c")):
        return True
    if zipfile.is_zipfile(path) or tarfile.is_tarfile(path):
        return True
    return False


def extract_zip_pages(raw_path, pages_dir, url_prefix):
    with zipfile.ZipFile(raw_path, "r") as zf:
        all_names = zf.namelist()
        entries = [name for name in all_names if is_valid_image_entry(name)]
        entries.sort(key=natural_key)
        if not entries:
            pdf_entries = sorted(
                (n for n in all_names if not n.endswith("/") and "__MACOSX" not in n.split("/") and n.lower().endswith(".pdf")),
                key=natural_key,
            )
            if pdf_entries:
                with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
                    tf.write(zf.read(pdf_entries[0]))
                    inner_pdf = tf.name
                try:
                    return extract_pdf_pages(inner_pdf, pages_dir, url_prefix)
                finally:
                    if os.path.exists(inner_pdf):
                        os.remove(inner_pdf)
            return [], None
        pages = []
        first_page_path = None
        for idx, entry in enumerate(entries, start=1):
            _, ext = posixpath.splitext(entry)
            page_item, disk_path = store_image_page(zf.read(entry), ext, pages_dir, idx, url_prefix)
            if idx == 1:
                first_page_path = disk_path
            pages.append(page_item)
        return pages, first_page_path


def extract_cbr_pages(raw_path, pages_dir, url_prefix):
    if zipfile.is_zipfile(raw_path):
        return extract_zip_pages(raw_path, pages_dir, url_prefix)

    stage_dir = tempfile.mkdtemp(prefix="cbr_extract_")
    try:
        extracted = False
        last_err = ""
        if tarfile.is_tarfile(raw_path):
            try:
                with tarfile.open(raw_path, "r:*") as tf:
                    tf.extractall(stage_dir)
                extracted = True
            except Exception as exc:
                last_err = str(exc)

        if not extracted:
            bsdtar = shutil.which("bsdtar")
            if bsdtar:
                res = subprocess.run([bsdtar, "-xf", raw_path, "-C", stage_dir], capture_output=True, text=True, timeout=300)
                if res.returncode == 0:
                    extracted = True
                elif res.stderr:
                    last_err = res.stderr.strip()

        if not extracted:
            for tool, args in (
                ("unar", lambda t: [t, "-quiet", "-output-directory", stage_dir, raw_path]),
                ("unrar", lambda t: [t, "x", "-y", "-inul", raw_path, stage_dir]),
                ("7z", lambda t: [t, "x", "-y", f"-o{stage_dir}", raw_path]),
                ("7zz", lambda t: [t, "x", "-y", f"-o{stage_dir}", raw_path]),
            ):
                exe = shutil.which(tool)
                if exe:
                    res = subprocess.run(args(exe), capture_output=True, text=True, timeout=300)
                    if res.returncode == 0:
                        extracted = True
                        break
                    if res.stderr:
                        last_err = res.stderr.strip()

        found_files = []
        found_pdfs = []
        for root, _, files in os.walk(stage_dir):
            for fname in files:
                full = os.path.join(root, fname)
                rel = os.path.relpath(full, stage_dir).replace(os.sep, "/")
                if "__MACOSX" in rel.split("/"):
                    continue
                if is_valid_image_entry(rel):
                    found_files.append((rel, full))
                elif fname.lower().endswith(".pdf") and not fname.startswith("."):
                    found_pdfs.append((rel, full))

        if not found_files:
            if found_pdfs:
                found_pdfs.sort(key=lambda pair: natural_key(pair[0]))
                return extract_pdf_pages(found_pdfs[0][1], pages_dir, url_prefix)
            if not extracted:
                if "passphrase" in last_err.lower() or "encrypted" in last_err.lower():
                    raise RuntimeError("This comic archive is encrypted / password-protected.")
                raise RuntimeError("Could not extract comic archive (check archive integrity or format).")
            return [], None

        found_files.sort(key=lambda pair: natural_key(pair[0]))
        pages = []
        first_page_path = None
        for idx, (rel, full) in enumerate(found_files, start=1):
            _, ext = os.path.splitext(rel)
            with open(full, "rb") as fh:
                page_item, disk_path = store_image_page(fh.read(), ext, pages_dir, idx, url_prefix)
            if idx == 1:
                first_page_path = disk_path
            pages.append(page_item)
        return pages, first_page_path
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)


def extract_pdf_pages(raw_path, pages_dir, url_prefix):
    swift = shutil.which("swift")
    if not swift:
        raise RuntimeError("PDF rendering requires Swift/PDFKit on macOS.")
    res = subprocess.run(
        [swift, "-e", _PDF_RENDER_SWIFT, raw_path, pages_dir],
        capture_output=True,
        text=True,
        timeout=1800,
    )
    if res.returncode != 0:
        raise RuntimeError(f"Failed to render PDF pages: {res.stderr.strip() or 'PDF error'}")

    rendered = sorted(
        (f for f in os.listdir(pages_dir) if f.lower().endswith(".jpg")),
        key=natural_key,
    )
    if not rendered:
        return [], None
    prefix = url_prefix.rstrip("/")
    pages = [{"type": "image", "url": f"{prefix}/{fname}"} for fname in rendered]
    return pages, os.path.join(pages_dir, rendered[0])


def _html_fragment_to_paragraphs(raw_doc):
    body_m = re.search(r"<body[^>]*>(.*?)</body>", raw_doc, flags=re.S | re.I)
    fragment = body_m.group(1) if body_m else raw_doc
    fragment = re.sub(r"<(script|style|head|title)[^>]*>.*?</\1>", "", fragment, flags=re.S | re.I)
    fragment = re.sub(r"<(br|hr)\s*/?>", "\n", fragment, flags=re.I)
    fragment = re.sub(r"</(p|div|h[1-6]|li|blockquote|section|article|tr)>", "\n\n", fragment, flags=re.I)
    plain = html_lib.unescape(re.sub(r"<[^>]+>", "", fragment))
    return [re.sub(r"\s+", " ", p).strip() for p in plain.split("\n\n") if p.strip()]


def _chunk_paragraphs_to_pages(paragraphs, target_words=280):
    """Split a flat list of paragraphs into ~target_words text reader pages."""
    pages = []
    buf = []
    words = 0
    for para in paragraphs:
        wc = len(para.split())
        if buf and words + wc > target_words:
            pages.append({"type": "text", "paragraphs": buf})
            buf = [para]
            words = wc
        else:
            buf.append(para)
            words += wc
    if buf:
        pages.append({"type": "text", "paragraphs": buf})
    return pages


def _extract_img_refs(raw_doc, doc_dir, all_names):
    img_attr_re = re.compile(r"""(?:src|href|xlink:href)\s*=\s*["']([^"']+)["']""", re.I)
    refs = []
    for match in img_attr_re.finditer(raw_doc):
        ref = urllib.parse.unquote(match.group(1).split("#", 1)[0].strip())
        if not ref or ref.startswith(("http://", "https://", "data:")):
            continue
        cand = posixpath.normpath(posixpath.join(doc_dir, ref)) if doc_dir else posixpath.normpath(ref)
        if cand in all_names and is_valid_image_entry(cand) and cand not in refs:
            refs.append(cand)
    return refs


def extract_epub_pages(raw_path, pages_dir, url_prefix, prefer_text=False):
    if not zipfile.is_zipfile(raw_path):
        raise RuntimeError("Invalid EPUB archive.")

    with zipfile.ZipFile(raw_path, "r") as zf:
        all_names = set(zf.namelist())
        opf_path = None
        if "META-INF/container.xml" in all_names:
            try:
                cont_root = ET.fromstring(zf.read("META-INF/container.xml"))
                for elem in cont_root.iter():
                    if elem.tag.endswith("rootfile") and elem.attrib.get("full-path"):
                        opf_path = elem.attrib["full-path"]
                        break
            except ET.ParseError:
                opf_path = None

        spine_docs = []
        manifest_images = []
        if opf_path and opf_path in all_names:
            opf_dir = posixpath.dirname(opf_path)
            try:
                opf_root = ET.fromstring(zf.read(opf_path))
                manifest_map = {}
                for item in opf_root.iter():
                    if item.tag.endswith("item") and item.attrib.get("id") and item.attrib.get("href"):
                        href = urllib.parse.unquote(item.attrib["href"].split("#", 1)[0])
                        resolved = posixpath.normpath(posixpath.join(opf_dir, href)) if opf_dir else posixpath.normpath(href)
                        media_type = item.attrib.get("media-type", "")
                        manifest_map[item.attrib["id"]] = (resolved, media_type)
                        if media_type.startswith("image/") and resolved in all_names and is_valid_image_entry(resolved):
                            manifest_images.append((item.attrib.get("properties", ""), resolved))
                for ref in opf_root.iter():
                    if ref.tag.endswith("itemref"):
                        idref = ref.attrib.get("idref")
                        if idref in manifest_map:
                            doc_path, _ = manifest_map[idref]
                            if doc_path in all_names:
                                spine_docs.append(doc_path)
            except ET.ParseError:
                pass

        docs_to_read = spine_docs or sorted(
            (n for n in all_names if n.lower().endswith((".xhtml", ".html", ".htm"))),
            key=natural_key,
        )

        ordered_image_paths = []
        seen_paths = set()
        doc_records = []
        total_words = 0

        for doc_path in docs_to_read:
            doc_dir = posixpath.dirname(doc_path)
            try:
                raw_doc = zf.read(doc_path).decode("utf-8", errors="replace")
            except Exception:
                continue
            doc_imgs = _extract_img_refs(raw_doc, doc_dir, all_names)
            for cand in doc_imgs:
                if cand not in seen_paths:
                    seen_paths.add(cand)
                    ordered_image_paths.append(cand)
            paras = _html_fragment_to_paragraphs(raw_doc)
            wc = sum(len(p.split()) for p in paras)
            total_words += wc
            doc_records.append((doc_imgs, paras, wc))

        if not ordered_image_paths:
            if manifest_images:
                covers = [
                    p for props, p in manifest_images
                    if "cover" in props.lower() or "cover" in posixpath.basename(p).lower()
                ]
                others = sorted((p for _, p in manifest_images if p not in covers), key=natural_key)
                ordered_image_paths = covers + others
            else:
                ordered_image_paths = sorted((n for n in all_names if is_valid_image_entry(n)), key=natural_key)

        words_per_image = total_words / max(len(ordered_image_paths), 1)
        has_substantial_prose = (prefer_text and total_words > 0) or (
            total_words >= 120 and words_per_image >= 35
        )
        if ordered_image_paths and not has_substantial_prose:
            pages = []
            first_page_path = None
            for idx, entry in enumerate(ordered_image_paths, start=1):
                _, ext = posixpath.splitext(entry)
                page_item, disk_path = store_image_page(zf.read(entry), ext, pages_dir, idx, url_prefix)
                if idx == 1:
                    first_page_path = disk_path
                pages.append(page_item)
            return pages, first_page_path

        # Prose-heavy / mixed book EPUB: extract optional cover first_page_path, plus clean spine pages
        first_page_path = None
        cover_candidates = [
            p for props, p in manifest_images
            if "cover" in props.lower() or "cover" in posixpath.basename(p).lower()
        ]
        cover_entry = (cover_candidates[0] if cover_candidates else None) or (
            ordered_image_paths[0] if ordered_image_paths else None
        )
        if cover_entry:
            _, ext = posixpath.splitext(cover_entry)
            _, first_page_path = store_image_page(zf.read(cover_entry), ext, pages_dir, 0, url_prefix)

        pages = []
        img_counter = 0
        emitted_imgs = set()
        for doc_imgs, paras, wc in doc_records:
            if doc_imgs and wc <= 20:
                for cand in doc_imgs:
                    if cand in emitted_imgs:
                        continue
                    emitted_imgs.add(cand)
                    img_counter += 1
                    _, ext = posixpath.splitext(cand)
                    page_item, disk_path = store_image_page(zf.read(cand), ext, pages_dir, img_counter, url_prefix)
                    if first_page_path is None:
                        first_page_path = disk_path
                    pages.append(page_item)
            if paras:
                pages.extend(_chunk_paragraphs_to_pages(paras, target_words=280))

        if not pages and ordered_image_paths:
            for idx, entry in enumerate(ordered_image_paths, start=1):
                _, ext = posixpath.splitext(entry)
                page_item, disk_path = store_image_page(zf.read(entry), ext, pages_dir, idx, url_prefix)
                if idx == 1 and first_page_path is None:
                    first_page_path = disk_path
                pages.append(page_item)
        return pages, first_page_path


def _plain_text_to_paragraphs(text):
    norm = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not norm:
        return []
    blocks = re.split(r"\n\s*\n+", norm)
    paragraphs = [re.sub(r"[ \t]+", " ", b.replace("\n", " ")).strip() for b in blocks if b.strip()]
    # If file uses single newlines with long lines, split by single newline when there's only one huge block
    if len(paragraphs) == 1 and len(norm.splitlines()) > 6:
        paragraphs = [re.sub(r"\s+", " ", line).strip() for line in norm.splitlines() if line.strip()]
    return paragraphs


def _read_text_file(raw_path):
    with open(raw_path, "rb") as fh:
        raw = fh.read()
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _extract_plain_text_pages(raw_path):
    text = _read_text_file(raw_path)
    paragraphs = _plain_text_to_paragraphs(text)
    return _chunk_paragraphs_to_pages(paragraphs, target_words=280), None


def _extract_fb2_pages(raw_path):
    text = _read_text_file(raw_path)
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return _extract_plain_text_pages(raw_path)

    paragraphs = []
    for elem in root.iter():
        tag = elem.tag.split("}", 1)[-1].lower()
        if tag in ("p", "subtitle", "v"):
            line = " ".join("".join(elem.itertext()).split())
            if line:
                paragraphs.append(line)
    if not paragraphs:
        paragraphs = _plain_text_to_paragraphs(" ".join(root.itertext()))
    return _chunk_paragraphs_to_pages(paragraphs, target_words=280), None


def _extract_textutil_pages(raw_path, ext_lower):
    textutil = _which_bin("textutil")
    if textutil:
        res = subprocess.run(
            [textutil, "-convert", "txt", "-encoding", "UTF-8", "-stdout", raw_path],
            capture_output=True,
            text=True,
            timeout=180,
        )
        if res.returncode == 0 and res.stdout.strip():
            paragraphs = _plain_text_to_paragraphs(res.stdout)
            if paragraphs:
                return _chunk_paragraphs_to_pages(paragraphs, target_words=280), None

    if ext_lower in (".html", ".htm"):
        paragraphs = _html_fragment_to_paragraphs(_read_text_file(raw_path))
        return _chunk_paragraphs_to_pages(paragraphs, target_words=280), None

    if ext_lower == ".docx" and zipfile.is_zipfile(raw_path):
        with zipfile.ZipFile(raw_path, "r") as zf:
            if "word/document.xml" in zf.namelist():
                xml_root = ET.fromstring(zf.read("word/document.xml"))
                paras = []
                for p_elem in xml_root.iter():
                    if p_elem.tag.endswith("}p") or p_elem.tag == "p":
                        line = " ".join("".join(p_elem.itertext()).split())
                        if line:
                            paras.append(line)
                return _chunk_paragraphs_to_pages(paras, target_words=280), None

    raise RuntimeError(f"Could not extract readable pages from {ext_lower.lstrip('.').upper()} file.")


def _sniff_is_epub(raw_path):
    try:
        with zipfile.ZipFile(raw_path, "r") as zf:
            names = set(zf.namelist())
            if "META-INF/container.xml" in names:
                return True
            if "mimetype" in names:
                return b"epub" in zf.read("mimetype").lower()
    except Exception:
        return False
    return False


def extract_document_pages(raw_path, ext_lower, pages_dir, url_prefix, prefer_text=False):
    """Extract flip-reader pages and optional first-page cover path from comic/book files."""
    try:
        with open(raw_path, "rb") as fh:
            head = fh.read(16)
    except OSError:
        head = b""

    if head.startswith(b"%PDF-") or ext_lower == ".pdf":
        return extract_pdf_pages(raw_path, pages_dir, url_prefix)

    if zipfile.is_zipfile(raw_path):
        if ext_lower == ".epub" or _sniff_is_epub(raw_path):
            return extract_epub_pages(raw_path, pages_dir, url_prefix, prefer_text=prefer_text)
        return extract_zip_pages(raw_path, pages_dir, url_prefix)

    if (
        head.startswith((b"Rar!\x1a\x07", b"RE~^", b"7z\xbc\xaf'\x1c"))
        or tarfile.is_tarfile(raw_path)
        or ext_lower in (".cbz", ".cbr", ".cnr", ".cb7", ".cbt", ".rar", ".7z", ".tar", ".zip")
    ):
        return extract_cbr_pages(raw_path, pages_dir, url_prefix)

    if ext_lower == ".epub":
        return extract_epub_pages(raw_path, pages_dir, url_prefix, prefer_text=prefer_text)
    if ext_lower in (".txt", ".md", ".markdown"):
        return _extract_plain_text_pages(raw_path)
    if ext_lower == ".fb2":
        return _extract_fb2_pages(raw_path)
    if ext_lower in TEXTUTIL_EXTENSIONS:
        return _extract_textutil_pages(raw_path, ext_lower)
    raise RuntimeError(f"Unsupported document format: {ext_lower or 'unknown'}")


def save_auto_cover(first_page_path, category, folder_key):
    """Copy a document's first page image into covers/<category>/ and return its /covers/ URL."""
    if not first_page_path or not os.path.isfile(first_page_path):
        return None
    _, ext = os.path.splitext(first_page_path)
    cover_dir = os.path.join(db_mod.COVERS_DIR, category)
    os.makedirs(cover_dir, exist_ok=True)
    fname = f"{folder_key}_auto{ext.lower()}"
    dest_path = os.path.join(cover_dir, fname)
    shutil.copy2(first_page_path, dest_path)
    return f"/covers/{category}/{fname}"


def _delete_local_storage_folder(url, root, url_prefix, folder_segment_index):
    """Delete the folder represented by a local media URL, without escaping its root."""
    if not url:
        return
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment:
        raise ValueError(f"Invalid local media URL: {url}")
    path = parsed.path
    if not path.startswith(url_prefix):
        return

    relative = path[len(url_prefix):]
    parts = relative.split("/")
    if (
        len(parts) <= folder_segment_index
        or any(not part or part in (".", "..") for part in parts)
    ):
        raise ValueError(f"Invalid local media URL: {url}")

    root_real = os.path.realpath(root)
    folder_real = os.path.realpath(
        os.path.join(root, *parts[:folder_segment_index + 1])
    )
    if folder_real == root_real or not folder_real.startswith(root_real + os.sep):
        raise ValueError(f"Local media URL escapes storage root: {url}")
    if os.path.isdir(folder_real):
        shutil.rmtree(folder_real)


def delete_cover_url(cover_url):
    """Delete a local /covers/<category>/<file> asset."""
    if not cover_url:
        return
    parsed = urllib.parse.urlsplit(cover_url)
    if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment:
        return
    path = parsed.path
    if not path.startswith("/covers/"):
        return

    parts = path[len("/covers/"):].split("/")
    if (
        len(parts) != 2
        or any(not part or part in (".", "..") for part in parts)
    ):
        raise ValueError(f"Invalid local cover URL: {cover_url}")

    root_real = os.path.realpath(db_mod.COVERS_DIR)
    cover_real = os.path.realpath(os.path.join(db_mod.COVERS_DIR, *parts))
    if cover_real == root_real or not cover_real.startswith(root_real + os.sep):
        raise ValueError(f"Local cover URL escapes storage root: {cover_url}")
    if os.path.isfile(cover_real):
        os.remove(cover_real)


def _delete_local_file(url, root, url_prefix):
    """Delete one local media file without allowing path traversal."""
    if not url:
        return
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment:
        raise ValueError(f"Invalid local media URL: {url}")
    path = parsed.path
    if not path.startswith(url_prefix):
        return

    relative = path[len(url_prefix):]
    parts = relative.split("/")
    if any(not part or part in (".", "..") for part in parts):
        raise ValueError(f"Invalid local media URL: {url}")

    root_real = os.path.realpath(root)
    file_real = os.path.realpath(os.path.join(root, *parts))
    if file_real == root_real or not file_real.startswith(root_real + os.sep):
        raise ValueError(f"Local media URL escapes storage root: {url}")
    if os.path.isfile(file_real):
        os.remove(file_real)


def delete_book_media(file_url, cover_url):
    _delete_local_storage_folder(file_url, db_mod.BOOKS_FILES_DIR, "/books_files/", 0)
    delete_cover_url(cover_url)


def delete_comic_volume_media(file_url, cover_url):
    _delete_local_storage_folder(
        file_url, db_mod.COMICS_FILES_DIR, "/comics_files/", 1
    )
    delete_cover_url(cover_url)


def delete_movie_media(video_url, cover_url):
    _delete_local_storage_folder(video_url, db_mod.VIDEOS_DIR, "/videos/", 1)
    delete_cover_url(cover_url)


def delete_tv_episode_media(video_url, preview_url):
    _delete_local_file(video_url, db_mod.VIDEOS_DIR, "/videos/")
    if video_url:
        parsed = urllib.parse.urlsplit(video_url)
        stem, ext = os.path.splitext(parsed.path)
        playable_url = f"{stem}_playable{ext}"
        _delete_local_file(playable_url, db_mod.VIDEOS_DIR, "/videos/")
    delete_cover_url(preview_url)


def delete_tv_season_media(show_id, season_id, cover_url):
    season_root = os.path.join(
        db_mod.VIDEOS_DIR,
        "tv_shows",
        f"show_{int(show_id)}",
        f"season_{int(season_id)}",
    )
    if os.path.isdir(season_root):
        shutil.rmtree(season_root)
    delete_cover_url(cover_url)


def delete_tv_show_media(show_id, cover_url):
    show_root = os.path.join(
        db_mod.VIDEOS_DIR, "tv_shows", f"show_{int(show_id)}"
    )
    if os.path.isdir(show_root):
        shutil.rmtree(show_root)
    delete_cover_url(cover_url)


def validate_media_url(val, prefix, field_name):
    """Validate optional active web URLs or stored local media URLs."""
    if val is None or val == "":
        return None, None
    if not isinstance(val, str):
        return None, f"{field_name} must be a string."
    cleaned = val.strip()
    if not cleaned:
        return None, None
    parsed = urllib.parse.urlsplit(cleaned)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return cleaned, None
    if not cleaned.startswith(prefix):
        return None, f"{field_name} must be an active http(s) URL or a stored {prefix} file."
    return cleaned, None


def is_direct_media_url(url):
    """Return whether a URL points to a direct browser-playable media file."""
    if not isinstance(url, str):
        return False
    parsed = urllib.parse.urlsplit(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    _, ext = os.path.splitext(parsed.path)
    return ext.lower() in VIDEO_MIMETYPES


def serialize_movie_row(row):
    """Serialize a movies sqlite3.Row with video/progress/watch-star fields."""
    movie = dict(row)
    watched = bool(movie.get("watched"))
    last_pos = round(float(movie.get("last_position_seconds") or 0), 2)
    in_progress = bool(movie.get("in_progress"))
    # Star appears ONLY when the user has started watching and has not finished yet.
    is_currently_watching = in_progress and last_pos > 0
    movie["watched"] = watched
    movie["video_url"] = movie.get("video_url")
    movie["web_url"] = movie.get("web_url")
    movie["original_video_path"] = movie.get("original_video_path")
    movie["duration_seconds"] = movie.get("duration_seconds")
    movie["last_position_seconds"] = last_pos
    movie["in_progress"] = in_progress
    movie["is_currently_watching"] = is_currently_watching
    return movie


def serialize_book_row(row):
    """Serialize a books sqlite3.Row without exposing pages_manifest_json."""
    in_progress = bool(row["in_progress"])
    total_pages = int(row["total_pages"] or 0)
    last_page = int(row["last_page"] or 1)
    if total_pages > 0:
        last_page = max(1, min(last_page, total_pages))
    return {
        "id": row["id"],
        "title": row["title"],
        "author": row["author"],
        "year": row["year"],
        "read": bool(row["read"]),
        "rating": row["rating"],
        "cover_url": row["cover_url"],
        "web_url": row["web_url"],
        "collection_id": row["collection_id"],
        "subcollection_id": row["subcollection_id"],
        "file_url": row["file_url"],
        "original_file_path": row["original_file_path"],
        "format": row["format"],
        "total_pages": total_pages,
        "last_page": last_page,
        "in_progress": in_progress,
        # Star appears ONLY once reading has started and disappears on completion.
        "is_currently_reading": in_progress,
    }
