"""The one module that touches a model. Everything else in Forge — the poses, the cleanup, the server, the
app that talks to it — runs against `Fake`, which draws a coloured figure over the skeleton it was given, so
the whole system is exercised without a GPU. `Diffusion` is the real thing: Stable Diffusion with a
ControlNet for the pose, an IP-Adapter for the reference image, and optionally a LoRA for the style. It
was written from the diffusers documentation, not run here; its first runs happen on the GPU box.

Two model families are wired. `sdxl` (default) needs ~12 GB of VRAM without offloading, ~8 with; `sd15`
runs in 6. Both are pulled from the Hugging Face hub on first use, several GB, once.
"""
from __future__ import annotations

import io
import os

FAMILIES = {
    "sdxl": {
        "base": "stabilityai/stable-diffusion-xl-base-1.0",
        "controlnet": "thibaud/controlnet-openpose-sdxl-1.0",
        "ip_adapter": ("h94/IP-Adapter", "sdxl_models", "ip-adapter_sdxl.bin"),
        "lora": "nerijs/pixel-art-xl",                          # a public pixel-art LoRA; trigger word "pixel art"
        "lora_file": "pixel-art-xl.safetensors",
        "size": 1024,
    },
    "sd15": {
        "base": "stable-diffusion-v1-5/stable-diffusion-v1-5",
        "controlnet": "lllyasviel/control_v11p_sd15_openpose",
        "ip_adapter": ("h94/IP-Adapter", "models", "ip-adapter_sd15.bin"),
        "lora": "",
        "size": 512,
    },
}

NEGATIVE = ("blurry, photo, photograph, realistic, 3d render, gradient, shadow on the ground, text, watermark, "
            "signature, cropped, out of frame, multiple characters, duplicate, deformed, extra limbs")


def prompt_for(prompt: str, style_notes: str = "") -> str:
    """What the model is asked. The flat green is what the cleanup keys out; 'full body' and 'centered'
    keep the figure inside the pose the ControlNet gives."""
    parts = ["pixel art sprite of " + prompt.strip().rstrip("."), "full body, centered, single character",
             "flat solid bright green background, no shadow"]
    if style_notes.strip():
        parts.insert(1, style_notes.strip())
    return ", ".join(parts)


class Fake:
    """Draws a figure the same shape as the skeleton, in a colour made from the prompt, over the green.
    Enough for the cleanup to key, crop, quantise and outline something recognisable."""
    name = "fake"
    size = 256

    def __init__(self, *_, **__):
        pass

    def status(self) -> dict:
        return {"device": "none", "family": "fake", "models": ["fake"], "vram_gb": 0}

    def generate(self, prompt: str, pose_rows: list, pose_size: int, reference_png: bytes | None,
                 seed: int, **_) -> tuple:
        """Returns (rows, w, h) of an RGBA picture on the green key."""
        from cleanup import KEY
        size = self.size
        rows = [bytearray((*KEY, 255) * size) for _ in range(size)]
        h = sum(prompt.encode("utf-8")) + seed
        tint = (60 + (h * 7) % 160, 40 + (h * 13) % 160, 50 + (h * 17) % 160)
        if reference_png:                                     # "the same character": borrow the reference's colour
            from pngio import png_decode
            rw, rh, rrows = png_decode(reference_png)
            counts = {}
            for row in rrows:
                for i in range(0, 4 * rw, 4):
                    if row[i + 3]:
                        c = tuple(row[i:i + 3])
                        counts[c] = counts.get(c, 0) + 1
            bright = {c: n for c, n in counts.items() if sum(c) >= 90} or counts   # not the outline
            if bright:
                tint = max(bright, key=bright.get)
        scale = size / pose_size
        thick = int(size * 0.06)
        for y in range(pose_size):
            src = pose_rows[y]
            for x in range(pose_size):
                if src[4 * x] or src[4 * x + 1] or src[4 * x + 2]:      # any skeleton colour
                    cx, cy = int(x * scale), int(y * scale)
                    for dy in range(-thick, thick + 1):
                        yy = cy + dy
                        if 0 <= yy < size:
                            row = rows[yy]
                            for dx in range(-thick, thick + 1):
                                xx = cx + dx
                                if 0 <= xx < size:
                                    shade = (dx * dx + dy * dy) * 60 // (thick * thick + 1)
                                    row[4 * xx:4 * xx + 4] = (max(0, tint[0] - shade), max(0, tint[1] - shade),
                                                              max(0, tint[2] - shade), 255)
        return rows, size, size


class Diffusion:
    """Stable Diffusion + ControlNet (OpenPose) + IP-Adapter, via diffusers. Loaded once, kept warm.

    Each optional piece — the ControlNet, the IP-Adapter, the LoRA — is loaded on its own and, if it will
    not load, left out and reported in `features`, so Forge comes up drawing *something* rather than not
    at all. `log` is called with every step, so what happened is in the log when nobody was watching."""
    name = "diffusion"

    def __init__(self, family: str = "sdxl", lora: str | None = None, offload: bool | None = None, log=print):
        import torch
        from diffusers import ControlNetModel
        cfg = FAMILIES[family]
        self.family, self.size, self.log = family, cfg["size"], log
        self.features = {"controlnet": False, "ip_adapter": False, "lora": ""}
        self.device = "cuda" if torch.cuda.is_available() else "mps" if getattr(torch.backends, "mps", None) \
            and torch.backends.mps.is_available() else "cpu"
        dtype = torch.float16 if self.device == "cuda" else torch.float32

        def fetch(cls, name, **kw):
            """The half-precision files when the GPU runs half precision — half the download, half the
            disk — falling back to the full-size ones for a repository that has no fp16 variant."""
            if dtype == torch.float16:
                try:
                    return cls.from_pretrained(name, variant="fp16", torch_dtype=dtype, **kw)
                except (OSError, ValueError, EnvironmentError):
                    print(f"  {name}: no fp16 variant, taking the full-size files", flush=True)
            return cls.from_pretrained(name, torch_dtype=dtype, **kw)

        log(f"loading the ControlNet {cfg['controlnet']} …")
        try:
            controlnet = fetch(ControlNetModel, cfg["controlnet"])
            self.features["controlnet"] = True
        except Exception as e:                                 # noqa: BLE001
            controlnet = None
            log(f"  the ControlNet did not load ({e}); poses will be ignored until it does")
        log(f"loading {cfg['base']} …")
        if controlnet is not None:
            if family == "sdxl":
                from diffusers import StableDiffusionXLControlNetPipeline as Pipe
            else:
                from diffusers import StableDiffusionControlNetPipeline as Pipe
            self.pipe = fetch(Pipe, cfg["base"], controlnet=controlnet, use_safetensors=True)
        else:
            if family == "sdxl":
                from diffusers import StableDiffusionXLPipeline as Pipe
            else:
                from diffusers import StableDiffusionPipeline as Pipe
            self.pipe = fetch(Pipe, cfg["base"], use_safetensors=True)
        repo, sub, weight = cfg["ip_adapter"]
        log(f"loading the IP-Adapter {repo}/{sub}/{weight} …")
        try:
            self.pipe.load_ip_adapter(repo, subfolder=sub, weight_name=weight)
            self.features["ip_adapter"] = True
        except Exception as e:                                 # noqa: BLE001
            log(f"  the IP-Adapter did not load ({e}); references will be ignored until it does")
        self.lora = lora if lora is not None else cfg["lora"]
        if self.lora:
            log(f"loading the LoRA {self.lora} …")
            try:
                self.pipe.load_lora_weights(self.lora, weight_name=cfg.get("lora_file") or None)
                self.features["lora"] = self.lora
            except Exception as e:                             # noqa: BLE001
                log(f"  the LoRA did not load ({e}); drawing without it")
        vram = torch.cuda.get_device_properties(0).total_memory / 2 ** 30 if self.device == "cuda" else 0
        if offload is None:
            offload = self.device == "cuda" and vram < 14
        if offload:
            self.pipe.enable_model_cpu_offload()               # fits SDXL in ~8 GB, slower
        else:
            self.pipe.to(self.device)
        self.pipe.enable_vae_slicing()
        self.vram = vram
        self.torch = torch

    def status(self) -> dict:
        name = self.torch.cuda.get_device_name(0) if self.device == "cuda" else self.device
        return {"device": name, "family": self.family, "models": [FAMILIES[self.family]["base"],
                FAMILIES[self.family]["controlnet"], self.lora or "(no lora)"], "vram_gb": round(self.vram, 1),
                "features": dict(self.features)}

    def generate(self, prompt: str, pose_rows: list, pose_size: int, reference_png: bytes | None, seed: int,
                 steps: int = 28, guidance: float = 6.5, control: float = 0.8, reference_strength: float = 0.6,
                 negative: str = NEGATIVE, **_) -> tuple:
        from PIL import Image
        pose = Image.frombytes("RGBA", (pose_size, pose_size), b"".join(bytes(r) for r in pose_rows)).convert("RGB")
        if pose.size != (self.size, self.size):
            pose = pose.resize((self.size, self.size), Image.NEAREST)
        generator = self.torch.Generator(device="cpu").manual_seed(seed)
        kwargs = {"prompt": prompt, "negative_prompt": negative, "num_inference_steps": steps,
                  "guidance_scale": guidance, "generator": generator}
        if self.features["controlnet"]:
            kwargs.update(image=pose, controlnet_conditioning_scale=control)
        if self.features["ip_adapter"]:
            if reference_png:
                reference = Image.open(io.BytesIO(reference_png)).convert("RGBA")
                flat = Image.new("RGB", reference.size, (0, 255, 0))
                flat.paste(reference, mask=reference.split()[3])
                self.pipe.set_ip_adapter_scale(reference_strength)
                kwargs["ip_adapter_image"] = flat.resize((224, 224), Image.NEAREST)
            else:
                self.pipe.set_ip_adapter_scale(0.0)
                kwargs["ip_adapter_image"] = Image.new("RGB", (224, 224), (0, 0, 0))
        size = self.size
        out_of_memory = self.torch.cuda.OutOfMemoryError if self.device == "cuda" else MemoryError
        for attempt in range(3):                               # out of memory: a smaller canvas, once or twice
            try:
                out = self.pipe(width=size, height=size, **kwargs).images[0].convert("RGBA")
                break
            except out_of_memory:
                if self.device == "cuda":
                    self.torch.cuda.empty_cache()
                if attempt == 2 or size <= 512:
                    raise
                previous, size = size, (768 if size > 768 else 512)
                self.log(f"  out of memory at {previous}; trying {size}")
                if "image" in kwargs:
                    kwargs["image"] = pose.resize((size, size), Image.NEAREST)
        raw = out.tobytes()
        w, h = out.size
        return [bytearray(raw[y * w * 4:(y + 1) * w * 4]) for y in range(h)], w, h


def load(kind: str = "", log=print, **kwargs):
    kind = kind or os.environ.get("FORGE_MODEL", "auto")
    if kind == "fake":
        return Fake()
    if kind == "auto":
        try:
            import torch  # noqa: F401
            import diffusers  # noqa: F401
        except ImportError:
            return Fake()
    return Diffusion(log=log, **kwargs)
