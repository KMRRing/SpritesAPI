"""Train a style LoRA on your own sprites, so the model draws your game natively.

    python train_lora.py --data forge-trainingset.zip --out lora/omen --steps 800

The zip is what SpritesAPI writes under View → Training set: one PNG per sprite and, beside each, a .txt
with its caption. This script fits a LoRA on the UNet of the same base model Forge generates with, using
peft through diffusers, then Forge is started with --lora lora/omen.

Written from the diffusers examples, not run here: it needs a GPU, and the first run may need a line
fixed. It is deliberately short — the point is that Claude Code on the GPU box can read all of it.
"""
from __future__ import annotations

import argparse
import io
import os
import random
import zipfile

from pipeline import FAMILIES


def load_pairs(zip_path: str, size: int) -> list:
    """(RGB image on flat green, caption) pairs — the sprites upscaled with nearest neighbour, on the same
    green the generator is asked for, so the model learns what Forge keys out."""
    from PIL import Image
    pairs = []
    with zipfile.ZipFile(zip_path) as z:
        names = z.namelist()
        for name in names:
            if not name.lower().endswith(".png"):
                continue
            caption_name = name[:-4] + ".txt"
            caption = z.read(caption_name).decode("utf-8").strip() if caption_name in names else ""
            sprite = Image.open(io.BytesIO(z.read(name))).convert("RGBA")
            scale = max(1, (size * 3 // 4) // max(sprite.width, sprite.height))
            big = sprite.resize((sprite.width * scale, sprite.height * scale), Image.NEAREST)
            canvas = Image.new("RGB", (size, size), (0, 255, 0))
            canvas.paste(big, ((size - big.width) // 2, size - big.height - size // 16), mask=big.split()[3])
            pairs.append((canvas, "pixel art sprite of " + (caption or os.path.basename(name)[:-4])
                          + ", flat solid bright green background"))
    if not pairs:
        raise SystemExit("no PNG files in that zip")
    return pairs


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True, help="the training-set zip from SpritesAPI")
    ap.add_argument("--out", default="lora/omen")
    ap.add_argument("--family", default="sdxl", choices=list(FAMILIES))
    ap.add_argument("--steps", type=int, default=800)
    ap.add_argument("--rank", type=int, default=16)
    ap.add_argument("--lr", type=float, default=1e-4)
    ap.add_argument("--batch", type=int, default=1)
    a = ap.parse_args(argv)

    import torch
    import torch.nn.functional as F
    from diffusers import AutoencoderKL, DDPMScheduler, UNet2DConditionModel
    from peft import LoraConfig
    from torchvision import transforms
    from transformers import AutoTokenizer, CLIPTextModel, CLIPTextModelWithProjection

    cfg = FAMILIES[a.family]
    device = "cuda" if torch.cuda.is_available() else "cpu"
    dtype = torch.float16 if device == "cuda" else torch.float32
    base = cfg["base"]
    pairs = load_pairs(a.data, cfg["size"])
    print(f"{len(pairs)} sprites, {a.steps} steps, rank {a.rank}, {base}")

    tokenizer = AutoTokenizer.from_pretrained(base, subfolder="tokenizer")
    text_encoder = CLIPTextModel.from_pretrained(base, subfolder="text_encoder", torch_dtype=dtype).to(device)
    if a.family == "sdxl":
        tokenizer_2 = AutoTokenizer.from_pretrained(base, subfolder="tokenizer_2")
        text_encoder_2 = CLIPTextModelWithProjection.from_pretrained(base, subfolder="text_encoder_2", torch_dtype=dtype).to(device)
    vae = AutoencoderKL.from_pretrained(base, subfolder="vae", torch_dtype=torch.float32).to(device)
    unet = UNet2DConditionModel.from_pretrained(base, subfolder="unet", torch_dtype=dtype).to(device)
    noise_scheduler = DDPMScheduler.from_pretrained(base, subfolder="scheduler")
    for m in (vae, text_encoder, unet):
        m.requires_grad_(False)
    if a.family == "sdxl":
        text_encoder_2.requires_grad_(False)

    unet.add_adapter(LoraConfig(r=a.rank, lora_alpha=a.rank, init_lora_weights="gaussian",
                                target_modules=["to_k", "to_q", "to_v", "to_out.0"]))
    params = [p for p in unet.parameters() if p.requires_grad]
    for p in params:
        p.data = p.data.float()
    optimizer = torch.optim.AdamW(params, lr=a.lr)
    to_tensor = transforms.Compose([transforms.ToTensor(), transforms.Normalize([0.5], [0.5])])

    def encode_text(caption: str):
        ids = tokenizer(caption, padding="max_length", max_length=tokenizer.model_max_length, truncation=True,
                        return_tensors="pt").input_ids.to(device)
        if a.family != "sdxl":
            return text_encoder(ids)[0], None
        out1 = text_encoder(ids, output_hidden_states=True)
        ids2 = tokenizer_2(caption, padding="max_length", max_length=tokenizer_2.model_max_length, truncation=True,
                           return_tensors="pt").input_ids.to(device)
        out2 = text_encoder_2(ids2, output_hidden_states=True)
        hidden = torch.cat([out1.hidden_states[-2], out2.hidden_states[-2]], dim=-1)
        return hidden, out2[0]

    unet.train()
    size = cfg["size"]
    for step in range(1, a.steps + 1):
        image, caption = random.choice(pairs)
        if random.random() < 0.5:
            image = image.transpose(0)                          # a mirrored sprite is the same sprite
        pixels = to_tensor(image).unsqueeze(0).to(device)
        with torch.no_grad():
            latents = vae.encode(pixels.float()).latent_dist.sample() * vae.config.scaling_factor
            latents = latents.to(dtype)
            hidden, pooled = encode_text(caption)
        noise = torch.randn_like(latents)
        t = torch.randint(0, noise_scheduler.config.num_train_timesteps, (1,), device=device).long()
        noisy = noise_scheduler.add_noise(latents, noise, t)
        if a.family == "sdxl":
            add_time = torch.tensor([[size, size, 0, 0, size, size]], device=device, dtype=dtype)
            pred = unet(noisy, t, hidden, added_cond_kwargs={"text_embeds": pooled, "time_ids": add_time}).sample
        else:
            pred = unet(noisy, t, hidden).sample
        loss = F.mse_loss(pred.float(), noise.float())
        loss.backward()
        optimizer.step()
        optimizer.zero_grad()
        if step % 25 == 0 or step == a.steps:
            print(f"step {step}/{a.steps}  loss {loss.item():.4f}", flush=True)

    os.makedirs(a.out, exist_ok=True)
    from peft.utils import get_peft_model_state_dict
    from diffusers.utils import convert_state_dict_to_diffusers
    state = convert_state_dict_to_diffusers(get_peft_model_state_dict(unet))
    from diffusers import StableDiffusionXLPipeline, StableDiffusionPipeline
    saver = StableDiffusionXLPipeline if a.family == "sdxl" else StableDiffusionPipeline
    saver.save_lora_weights(a.out, unet_lora_layers=state)
    print(f"saved to {a.out} — start Forge with --lora {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
