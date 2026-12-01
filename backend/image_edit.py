"""Edit an uploaded image with the local ComfyUI runtime."""

import base64
from contextlib import contextmanager
import json
import math
from pathlib import Path
import re
import secrets
import struct
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

import agent


MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_PROMPT_LENGTH = 2000
_MAX_OUTPUT_BYTES = 32 * 1024 * 1024
_PNG_HEADER = b"\x89PNG\r\n\x1a\n"
_JPEG_SOF = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
             0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
_EDIT_LOCK = threading.Lock()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

PRESETS = {
    "general": ("Match the original composition, light, palette and visual style.",
                "warped forms, doubled outlines, artifacts, inconsistent lighting", 0.27, 0.61),
    "portrait": ("Match the person's identity, pose, expression and gaze. Natural facial features, "
                 "coherent eye alignment, defined nose and lips, lighting matching the original.",
                 "warped face, double eyes, misaligned pupils, melted lips, changed identity", 0.31, 0.50),
    "action": ("Preserve the subject, motion, pose and body proportions. Keep the face clearly "
                "defined with natural eyes, nose and mouth.",
                "warped face, fused limbs, extra joints, change of pose, motion smear", 0.30, 0.53),
    "group": ("Preserve the original number of people, their identities, positions and poses. Give each "
               "person distinct, coherent facial features.",
               "duplicate faces, fused heads, warped features, extra people, changed identity", 0.28, 0.52),
    "vehicles": ("Keep the intended vehicles and the original perspective. Each remaining vehicle "
                  "rests on the road with contact shadows. Reconstruct exposed road, barriers and background naturally.",
                  "repeated vehicles, floating cars, doubled wheels, duplicate silhouettes, detached shadows", 0.34, 0.83),
}


class ImageEditError(RuntimeError):
    """The local editor could not process an otherwise valid request."""


def _image_size(data, *, mask=False):
    if not isinstance(data, bytes) or not data or len(data) > MAX_IMAGE_BYTES:
        raise ValueError("图像文件为空或超过 10 MB")
    if data.startswith(_PNG_HEADER) and data[8:16] == b"\x00\x00\x00\x0dIHDR" and len(data) >= 33:
        width, height = struct.unpack_from(">II", data, 16)
        extension = "png"
    elif not mask and data.startswith(b"\xff\xd8"):
        width, height = _jpeg_size(data)
        extension = "jpg"
    else:
        raise ValueError("遮罩必须是 PNG" if mask else "请选择 PNG 或 JPEG 原图")
    if not (16 <= width <= 4096 and 16 <= height <= 4096 and width * height <= 12_000_000):
        raise ValueError("图片尺寸超出支持范围（单边 16–4096 像素，最多 1200 万像素）")
    return width, height, extension


def _jpeg_size(data):
    offset = 2
    while offset < len(data) and data[offset] == 0xFF:
        while data[offset] == 0xFF:
            offset += 1
            if offset >= len(data):
                raise ValueError("JPEG 文件不完整")
        marker = data[offset]
        offset += 1
        if offset + 2 > len(data) or marker == 0xDA:
            break
        length = int.from_bytes(data[offset:offset + 2], "big")
        if length < 2 or offset + length > len(data):
            break
        if marker in _JPEG_SOF and length >= 8:
            height, width = struct.unpack_from(">HH", data, offset + 3)
            return width, height
        offset += length
    raise ValueError("JPEG 文件不完整或无法识别")


def _read(path, *, data=None, content_type=None, timeout=20, limit=2 * 1024 * 1024):
    headers = {"Content-Type": content_type} if content_type else {}
    request = urllib.request.Request(agent.COMFY_API + path, data=data, headers=headers)
    try:
        with _HTTP.open(request, timeout=timeout) as response:
            body = response.read(limit + 1)
    except urllib.error.HTTPError as error:
        raise ImageEditError(f"ComfyUI 返回 HTTP {error.code}（{path.split('?')[0]}）") from error
    except (OSError, urllib.error.URLError) as error:
        raise ImageEditError(f"无法连接本地 ComfyUI（{path.split('?')[0]}）") from error
    if len(body) > limit:
        raise ImageEditError("ComfyUI 返回的数据过大")
    return body


def _json(path, payload=None, **kwargs):
    if payload is not None:
        kwargs.update(data=json.dumps(payload).encode("utf-8"), content_type="application/json")
    try:
        body = json.loads(_read(path, **kwargs))
    except (UnicodeError, ValueError) as error:
        raise ImageEditError("ComfyUI 返回了无法读取的结果") from error
    if not isinstance(body, dict):
        raise ImageEditError("ComfyUI 返回了无法读取的结果")
    return body


def _upload(data, name):
    boundary = f"ldc{uuid.uuid4().hex}"
    mime = "image/png" if name.endswith(".png") else "image/jpeg"
    prefix = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"type\"\r\n\r\ntemp\r\n"
              f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"{name}\"\r\n"
              f"Content-Type: {mime}\r\n\r\n").encode("ascii")
    suffix = f"\r\n--{boundary}--\r\n".encode("ascii")
    response = _json("/upload/image", data=prefix + data + suffix, timeout=35,
                     content_type=f"multipart/form-data; boundary={boundary}")
    uploaded = response.get("name")
    if uploaded != name or response.get("subfolder") or response.get("type") != "temp":
        raise ImageEditError("无法确认已上传的原图或遮罩")
    return uploaded + " [temp]"


def _checkpoint():
    info = _json("/object_info/CheckpointLoaderSimple")
    required = info.get("CheckpointLoaderSimple", {}).get("input", {}).get("required", {})
    entries = (required.get("ckpt_name") or [[]])[0]
    candidates = []
    for entry in entries:
        lower = entry.lower()
        if any(word in lower for word in ("turbo", "lightning", "hyper", "lcm", "refiner", "inpaint")):
            continue
        if re.search(r"xl(?:[^a-z]|$)", lower):
            candidates.append(entry)
    base = next((name for name in candidates if "sd_xl_base" in name.lower()), None)
    if not candidates:
        raise ImageEditError("原图编辑需要常规 SDXL 检查点，例如 sd_xl_base_1.0.safetensors")
    return base or candidates[0]


@contextmanager
def _runtime():
    try:
        ready = bool(_json("/system_stats", timeout=2).get("system"))
    except ImageEditError:
        ready = False
    if ready:
        yield
        return
    runtime = Path(agent.COMFY_BAT).parent
    python = runtime / "python_embeded" / "python.exe"
    if not python.is_file():
        raise ImageEditError("找不到本机 ComfyUI，请先启动它")
    port = str(urllib.parse.urlsplit(agent.COMFY_API).port or 8188)
    with tempfile.TemporaryDirectory(prefix="star-radar-comfy-") as temp:
        try:
            process = subprocess.Popen(
                [str(python), "-s", r"ComfyUI\main.py", "--windows-standalone-build",
                 "--listen", "127.0.0.1", "--port", port, "--temp-directory", temp,
                 "--disable-assets", "--disable-metadata"], cwd=runtime,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as error:
            raise ImageEditError("无法启动本机 ComfyUI") from error
        try:
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise ImageEditError("本机 ComfyUI 启动失败")
                try:
                    if _json("/system_stats", timeout=2).get("system"):
                        break
                except ImageEditError:
                    pass
                time.sleep(1)
            else:
                raise ImageEditError("等待 ComfyUI 启动超时")
            yield
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=6)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def _workflow(original, mask, checkpoint, prompt, preset, width, height):
    detail, negative, full_strength, mask_strength = PRESETS[preset]
    scale = min(1.0, math.sqrt(1_310_720 / (width * height)), 1536 / max(width, height))
    working_width = max(16, round(width * scale / 8) * 8)
    working_height = max(16, round(height * scale / 8) * 8)

    def node(class_type, **inputs):
        return {"class_type": class_type, "inputs": inputs}

    workflow = {
        "1": node("CheckpointLoaderSimple", ckpt_name=checkpoint),
        "2": node("LoadImage", image=original),
        "3": node("ImageScale", image=["2", 0], upscale_method="bicubic", crop="disabled",
                  width=working_width, height=working_height),
        "4": node("VAEEncode", pixels=["3", 0], vae=["1", 2]),
        "5": node("CLIPTextEncode", text=f"{prompt}\n{detail}", clip=["1", 1]),
        "6": node("CLIPTextEncode", text=negative, clip=["1", 1]),
        "7": node("KSampler", model=["1", 0], positive=["5", 0], negative=["6", 0],
                  seed=secrets.randbits(63), steps=26, cfg=5.75,
                  sampler_name="dpmpp_2m", scheduler="karras",
                  denoise=mask_strength if mask else full_strength, latent_image=["4", 0]),
        "8": node("VAEDecode", samples=["7", 0], vae=["1", 2]),
        "9": node("ImageScale", image=["8", 0], upscale_method="bicubic", crop="disabled",
                  width=width, height=height),
        "10": node("PreviewImage", images=["9", 0]),
    }
    if mask:
        workflow["11"] = node("LoadImageMask", image=mask, channel="red")
        if preset == "vehicles":
            workflow["12"] = node("VAEEncodeForInpaint", pixels=["3", 0], vae=["1", 2],
                                  mask=["11", 0], grow_mask_by=8)
        else:
            workflow["12"] = node("SetLatentNoiseMask", samples=["4", 0], mask=["11", 0])
        workflow["7"]["inputs"]["latent_image"] = ["12", 0]
        workflow["13"] = node("ImageCompositeMasked", destination=["2", 0], source=["9", 0],
                              x=0, y=0, resize_source=False, mask=["11", 0])
        workflow["10"]["inputs"]["images"] = ["13", 0]
    return workflow


def _result(prompt_id):
    deadline = time.monotonic() + 480
    path = "/history/" + urllib.parse.quote(prompt_id, safe="")
    while time.monotonic() < deadline:
        item = _json(path).get(prompt_id) or {}
        status = item.get("status") or {}
        if status.get("status_str") == "error":
            messages = status.get("messages") or []
            error_info = next((data for kind, data in messages if kind == "execution_error"), {})
            text = str(error_info.get("exception_message") or "请检查本机 ComfyUI 的运行状态")
            raise ImageEditError(f"ComfyUI 编辑失败：{text[:250]}")
        images = (item.get("outputs") or {}).get("10", {}).get("images") or []
        if images:
            result = images[0]
            if not result.get("filename"):
                raise ImageEditError("ComfyUI 没有返回生成图片")
            query = urllib.parse.urlencode({"filename": result["filename"],
                                           "type": result.get("type", "temp"),
                                           "subfolder": result.get("subfolder", "")})
            image = _read("/view?" + query, timeout=35, limit=_MAX_OUTPUT_BYTES)
            if not image.startswith(_PNG_HEADER):
                raise ImageEditError("ComfyUI 返回的结果不是 PNG")
            return image
        time.sleep(1)
    raise ImageEditError("原图编辑超时")


def edit_image(image: bytes, prompt: str, mask: bytes | None = None,
               preset: str = "general") -> dict:
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > MAX_PROMPT_LENGTH:
        raise ValueError("请填写编辑要求（最多 2000 字）")
    if not isinstance(preset, str) or preset not in PRESETS:
        raise ValueError("未知原图编辑模板")
    width, height, extension = _image_size(image)
    if mask is not None and _image_size(mask, mask=True)[:2] != (width, height):
        raise ValueError("遮罩尺寸必须与原图一致")
    if not _EDIT_LOCK.acquire(blocking=False):
        raise ImageEditError("已有原图编辑任务正在运行")
    try:
        edit_id = uuid.uuid4().hex
        with _runtime():
            checkpoint = _checkpoint()
            original_name = _upload(image, f"star-radar-source-{edit_id}.{extension}")
            mask_name = _upload(mask, f"star-radar-mask-{edit_id}.png") if mask is not None else None
            workflow = _workflow(original_name, mask_name, checkpoint, prompt.strip(), preset, width, height)
            submitted = _json("/prompt", {"prompt": workflow})
            prompt_id = submitted.get("prompt_id")
            if not isinstance(prompt_id, str) or not prompt_id:
                raise ImageEditError("ComfyUI 没有接受原图编辑工作流")
            output = _result(prompt_id)

        folder = Path(agent.OUTPUT_DIR)
        path = folder / f"star-radar-edit-{edit_id}.png"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as file:
                file.write(output)
        except OSError as error:
            raise ImageEditError("无法保存编辑后的图片") from error
        return {"image": "data:image/png;base64," + base64.b64encode(output).decode("ascii"),
                "path": str(path), "model": checkpoint}
    finally:
        _EDIT_LOCK.release()
