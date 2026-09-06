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
        "vae": "madebyollin/sdxl-vae-fp16-fix",                  # the base VAE overflows in fp16, so diffusers upcasts it
                                                               # to fp32 on every decode; this one does not need to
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

NEGATIVE = ("blurry, photo, photograph, realistic, 3d render, gradient, shadow on the ground, floor, scenery, "
            "background details, texture, pattern, frame, border, text, watermark, signature, cropped, out of "
            "frame, multiple characters, duplicate, deformed, extra limbs")


LIMIT = 75                                                     # CLIP reads 77 tokens; two are its own markers


def count_tokens(text: str, tokenizer=None) -> int:
    if tokenizer is not None:
        try:
            return len(tokenizer(text, add_special_tokens=False).input_ids)
        except Exception:                                      # noqa: BLE001
            pass
    return max(1, len(text) // 4 + text.count(",") // 2)     # near enough without a tokenizer


def fit(pieces: list, limit: int, tokenizer=None) -> tuple:
    """Take pieces in order while they fit under `limit` tokens. Returns (kept, rest)."""
    kept, used = [], 0
    for i, piece in enumerate(pieces):
        n = count_tokens(piece + ",", tokenizer)
        if used + n > limit:
            return kept, pieces[i:]
        kept.append(piece)
        used += n
    return kept, []


def sentences(text: str) -> list:
    """A description split where it can be cut: at sentence ends, then at semicolons."""
    out = []
    for chunk in text.replace(";", ".").split("."):
        chunk = chunk.strip()
        if chunk:
            out.append(chunk)
    return out


def prompts_for(prompt: str, style_notes: str = "", count: int = 1, tokenizer=None) -> tuple:
    """(prompt, prompt_2): what the two text encoders are told.

    CLIP reads 77 tokens and drops the rest — so the structure comes first (what kind of picture, how many
    figures, the flat magenta the cleanup keys out), then as much of the description as fits, cut at a
    sentence. SDXL's second encoder gets its own 77: the rest of the description and the style line, with
    the structure repeated in brief. One encoder or two, every word is read by something."""
    if count > 1:
        head = (f"pixel art character sheet, the same single character drawn {count} times in {count} poses, "
                f"figures apart on a flat magenta background")
    else:
        head = "pixel art sprite of one character, full body, centered, on a flat magenta background"
    parts = sentences(prompt)
    kept, rest = fit(parts, LIMIT - count_tokens(head, tokenizer) - 2, tokenizer)
    first = ", ".join([head] + kept)
    tail = "flat magenta background, no shadow, pixel art"
    second_parts = ([style_notes.strip()] if style_notes.strip() else []) + rest   # the style line is short and always wanted
    kept2, _ = fit(second_parts, LIMIT - count_tokens(tail, tokenizer) - 2, tokenizer)
    second = ", ".join(kept2 + [tail])
    return first, second


def prompt_for(prompt: str, style_notes: str = "") -> str:
    """The first encoder's text alone — kept for callers that want one string."""
    return prompts_for(prompt, style_notes)[0]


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
                 seed: int, width: int = 0, height: int = 0, **_) -> tuple:
        """Returns (rows, w, h) of an RGBA picture on the green key, the size of the control image."""
        from cleanup import KEY
        pose_w = len(pose_rows[0]) // 4 if pose_rows else pose_size
        pose_h = len(pose_rows)
        scale = self.size / max(pose_w, pose_h)
        size_w, size_h = max(8, int(pose_w * scale)), max(8, int(pose_h * scale))
        rows = [bytearray((*KEY, 255) * size_w) for _ in range(size_h)]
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
        thick = max(2, int(min(size_w, size_h) * 0.04))
        for y in range(pose_h):
            src = pose_rows[y]
            for x in range(pose_w):
                if src[4 * x] or src[4 * x + 1] or src[4 * x + 2]:      # any skeleton colour
                    cx, cy = int(x * scale), int(y * scale)
                    for dy in range(-thick, thick + 1):
                        yy = cy + dy
                        if 0 <= yy < size_h:
                            row = rows[yy]
                            for dx in range(-thick, thick + 1):
                                xx = cx + dx
                                if 0 <= xx < size_w:
                                    shade = (dx * dx + dy * dy) * 24 // (thick * thick + 1)   # gentle: the tint stays dominant
                                    row[4 * xx:4 * xx + 4] = (max(0, tint[0] - shade), max(0, tint[1] - shade),
                                                              max(0, tint[2] - shade), 255)
        return rows, size_w, size_h


class TooSlow(Exception):
    """A step that takes many times longer than the card can do is the Windows driver paging VRAM into
    system RAM. There is no error to catch, so the step timer is the detector."""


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
        extras = {}
        if cfg.get("vae") and dtype == torch.float16:
            try:
                from diffusers import AutoencoderKL
                extras["vae"] = AutoencoderKL.from_pretrained(cfg["vae"], torch_dtype=dtype)
                log(f"  VAE {cfg['vae']}: decodes in fp16, no upcast")
            except Exception as e:                             # noqa: BLE001
                log(f"  the fp16 VAE did not load ({e}); the base one will upcast on each decode")
        log(f"loading {cfg['base']} …")
        if controlnet is not None:
            if family == "sdxl":
                from diffusers import StableDiffusionXLControlNetPipeline as Pipe
            else:
                from diffusers import StableDiffusionControlNetPipeline as Pipe
            self.pipe = fetch(Pipe, cfg["base"], controlnet=controlnet, use_safetensors=True, **extras)
        else:
            if family == "sdxl":
                from diffusers import StableDiffusionXLPipeline as Pipe
            else:
                from diffusers import StableDiffusionPipeline as Pipe
            self.pipe = fetch(Pipe, cfg["base"], use_safetensors=True, **extras)
        if "vae" in extras:
            try:
                self.pipe.vae.config.force_upcast = False
            except Exception:                                  # noqa: BLE001
                pass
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
        self.vram = vram
        self.torch = torch
        self.tokenizer = getattr(self.pipe, "tokenizer", None)
        if offload is None:
            offload = self.device == "cuda" and vram < 14
        if offload:
            try:
                self.pipe.enable_model_cpu_offload()           # fits SDXL in ~8 GB, slower
            except Exception as e:                             # noqa: BLE001
                log(f"  offloading is not available ({e}); loading everything onto the GPU")
                self.pipe.to(self.device)
        else:
            self.pipe.to(self.device)
        # Niceties, each optional: diffusers has moved these between versions, and none is worth a failed load.
        # On a small card, attention slicing trades a little speed for a lot of headroom — far better than
        # the Windows driver paging the model into system RAM, which is thirty times slower and raises nothing.
        small = self.device == "cuda" and vram < 14
        for name, call in (("vae slicing", lambda: self.pipe.vae.enable_slicing()),
                           ("vae tiling", lambda: self.pipe.vae.enable_tiling()),
                           ("attention slicing", lambda: self.pipe.enable_attention_slicing("auto") if small else None)):
            try:
                call()
            except Exception as e:                             # noqa: BLE001
                log(f"  {name}: not available ({type(e).__name__}); carrying on without")
        log("  loaded")

    def release(self) -> None:
        """Give the card back what the last run left behind, so the next one does not start in the red."""
        import gc
        gc.collect()
        if self.device == "cuda":
            self.torch.cuda.empty_cache()

    def status(self) -> dict:
        name = self.torch.cuda.get_device_name(0) if self.device == "cuda" else self.device
        return {"device": name, "family": self.family, "models": [FAMILIES[self.family]["base"],
                FAMILIES[self.family]["controlnet"], self.lora or "(no lora)"], "vram_gb": round(self.vram, 1),
                "features": dict(self.features)}

    def generate(self, prompt: str, pose_rows: list, pose_size: int, reference_png: bytes | None, seed: int,
                 steps: int = 28, guidance: float = 6.5, control: float = 0.8, reference_strength: float = 0.6,
                 negative: str = NEGATIVE, width: int = 0, height: int = 0, prompt_2: str = "", progress=None,
                 **_) -> tuple:
        from PIL import Image
        from cleanup import KEY
        pose_w = len(pose_rows[0]) // 4 if pose_rows else pose_size
        pose_h = len(pose_rows)
        pose = Image.frombytes("RGBA", (pose_w, pose_h), b"".join(bytes(r) for r in pose_rows)).convert("RGB")
        width, height = width or pose_w, height or pose_h
        width, height = max(512, width // 64 * 64), max(512, height // 64 * 64)   # the model wants multiples of 64
        if pose.size != (width, height):
            pose = pose.resize((width, height), Image.NEAREST)
        generator = self.torch.Generator(device="cpu").manual_seed(seed)
        kwargs = {"prompt": prompt, "negative_prompt": negative, "num_inference_steps": steps,
                  "guidance_scale": guidance, "generator": generator}
        if prompt_2 and self.family == "sdxl":
            kwargs["prompt_2"] = prompt_2                      # the second encoder's own 77 tokens
        if self.features["controlnet"]:
            kwargs.update(image=pose, controlnet_conditioning_scale=control)
        if self.features["ip_adapter"]:
            if reference_png:
                reference = Image.open(io.BytesIO(reference_png)).convert("RGBA")
                flat = Image.new("RGB", reference.size, KEY)
                flat.paste(reference, mask=reference.split()[3])
                self.pipe.set_ip_adapter_scale(reference_strength)
                kwargs["ip_adapter_image"] = flat.resize((224, 224), Image.NEAREST)
            else:
                self.pipe.set_ip_adapter_scale(0.0)
                kwargs["ip_adapter_image"] = Image.new("RGB", (224, 224), (0, 0, 0))
        out_of_memory = self.torch.cuda.OutOfMemoryError if self.device == "cuda" else MemoryError
        import time as _time
        for attempt in range(3):                               # out of memory, or silently paging: a smaller canvas
            marks = []

            def watch(pipe, step, timestep, extra):
                marks.append(_time.time())
                if progress:
                    progress(step + 1, steps)
                if len(marks) >= 3 and self.device == "cuda":
                    per_step = (marks[-1] - marks[0]) / (len(marks) - 1)
                    if per_step > 30 and max(width, height) > 512:
                        raise TooSlow(f"{per_step:.0f}s a step at {width}x{height}")
                return extra

            try:
                self.release()
                out = self.pipe(width=width, height=height, callback_on_step_end=watch, **kwargs).images[0].convert("RGBA")
                break
            except (out_of_memory, TooSlow) as e:
                self.release()
                if attempt == 2 or max(width, height) <= 512:
                    raise
                previous = (width, height)
                width, height = max(512, width * 3 // 4 // 64 * 64), max(512, height * 3 // 4 // 64 * 64)
                self.log(f"  {'out of memory' if not isinstance(e, TooSlow) else 'paging (' + str(e) + ')'} at {previous}; trying {(width, height)}")
                if "image" in kwargs:
                    kwargs["image"] = pose.resize((width, height), Image.NEAREST)
        self.release()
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
