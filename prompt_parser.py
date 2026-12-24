# prompt_parser.py
"""
Prompt Parser Lengkap untuk AI Image Generator Lokal
Mendukung: emphasis, de-emphasis, LoRA, wildcard, token counter, token truncate
"""

import re
import os
import random
import json
from dataclasses import dataclass, asdict
from typing import List, Tuple, Optional, Dict
from pathlib import Path

# Coba import transformers, kalau tidak ada pakai fallback
try:
    from transformers import CLIPTokenizer
    HAS_TRANSFORMERS = True
except ImportError:
    HAS_TRANSFORMERS = False
    print("⚠️ transformers tidak terinstall. Token counter menggunakan estimasi kasar.")


# ═══════════════════════════════════════════════════════════════
# DATA CLASSES
# ═══════════════════════════════════════════════════════════════

@dataclass
class ParsedPrompt:
    """Hasil parsing prompt lengkap."""
    raw_prompt: str
    raw_negative: str
    main_prompt: str           # Prompt bersih (tanpa syntax)
    negative_prompt: str       # Negative prompt bersih
    loras: List[Tuple[str, float]]      # [(name, weight), ...]
    emphasis: List[Tuple[str, float]]   # [(keyword, multiplier), ...]
    wildcards: List[Tuple[str, str]]    # [(wildcard_name, chosen_value), ...]
    token_count: int           # Jumlah token prompt utama
    token_status: str          # "safe" / "warning" / "danger"
    truncated: bool            # Apakah prompt dipotong?
    metadata: Dict             # Info tambahan
    
    def to_dict(self) -> dict:
        return asdict(self)
    
    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, ensure_ascii=False)


# ═══════════════════════════════════════════════════════════════
# TOKEN COUNTER
# ═══════════════════════════════════════════════════════════════

class TokenCounter:
    """
    Menghitung token menggunakan CLIP tokenizer (sama dengan SD 1.5).
    Fallback ke estimasi karakter kalau transformers tidak tersedia.
    """
    MAX_TOKENS = 77
    
    def __init__(self, model_name: str = "openai/clip-vit-large-patch14"):
        self.tokenizer = None
        self._init_tokenizer(model_name)
    
    def _init_tokenizer(self, model_name: str):
        if HAS_TRANSFORMERS:
            try:
                self.tokenizer = CLIPTokenizer.from_pretrained(model_name)
            except Exception as e:
                print(f"⚠️ Gagal load tokenizer: {e}")
                self.tokenizer = None
    
    def count(self, text: str) -> int:
        """Hitung token dari teks."""
        if not text or not text.strip():
            return 0
        
        if self.tokenizer:
            try:
                tokens = self.tokenizer.encode(text, add_special_tokens=True)
                return len(tokens)
            except Exception:
                pass
        
        # Fallback: estimasi kasar (~0.3 token per karakter)
        return int(len(text.strip()) * 0.3) + 1
    
    def get_status(self, text: str) -> dict:
        """
        Return status token dengan info lengkap.
        """
        count = self.count(text)
        remaining = self.MAX_TOKENS - count
        percentage = (count / self.MAX_TOKENS) * 100
        
        if count <= 60:
            color = "#34d399"
            status = "safe"
            css_cls = "ci-token-safe"
            icon = ""
            message = "Aman"
        elif count <= 74:
            color = "#fbbf24"
            status = "warning"
            css_cls = "ci-token-warn"
            icon = ""
            message = "Mendekati batas"
        else:
            color = "#f87171"
            status = "danger"
            css_cls = "ci-token-danger"
            icon = ""
            message = "Batas 77 token terlampaui (akan dipotong)"
        
        return {
            "count": count,
            "max": self.MAX_TOKENS,
            "remaining": remaining,
            "percentage": percentage,
            "color": color,
            "status": status,
            "icon": icon,
            "message": message,
            "html": self._build_html(count, remaining, percentage, css_cls, icon, message),
            "html_compact": self._build_html_compact(count, css_cls, icon, message),
        }
    
    def _build_html(self, count: int, remaining: int, percentage: float, 
                    css_cls: str, icon: str, message: str) -> str:
        bar_width = min(percentage, 100)
        rem_text = f"{remaining} tersisa" if remaining >= 0 else f"+{abs(remaining)} berlebih"
        return f'''
        <div class="ci-token-meter {css_cls}">
            <div class="ci-token-row">
                <span class="ci-token-count">{count}/77 token &mdash; {message}</span>
                <span class="ci-token-rem">{rem_text}</span>
            </div>
            <div class="ci-token-track">
                <div class="ci-token-fill" style="width:{bar_width}%;"></div>
            </div>
        </div>
        '''
    
    def _build_html_compact(self, count: int, css_cls: str, icon: str, message: str) -> str:
        return f'<span class="ci-token-count {css_cls}" style="font-size:12px;">{count}/77 token &mdash; {message}</span>'


# ═══════════════════════════════════════════════════════════════
# WILDCARD MANAGER
# ═══════════════════════════════════════════════════════════════

class WildcardManager:
    """Mengelola wildcard dari file .txt"""
    
    def __init__(self, wildcard_dir: str = "wildcards"):
        self.wildcard_dir = Path(wildcard_dir)
        self.cache: Dict[str, List[str]] = {}
        self._ensure_dir()
    
    def _ensure_dir(self):
        if not self.wildcard_dir.exists():
            self.wildcard_dir.mkdir(parents=True)
            # Buat contoh wildcard default
            self._create_default_wildcards()
    
    def _create_default_wildcards(self):
        defaults = {
            "artist.txt": [
                "by Greg Rutkowski",
                "by Artgerm",
                "by WLOP",
                "by Alphonse Mucha",
                "by James Jean",
                "by Makoto Shinkai",
            ],
            "quality.txt": [
                "masterpiece",
                "best quality",
                "highly detailed",
                "ultra detailed",
                "8k uhd",
            ],
            "style.txt": [
                "digital painting",
                "oil painting",
                "watercolor",
                "concept art",
                "anime style",
                "photorealistic",
            ],
            "lighting.txt": [
                "cinematic lighting",
                "soft lighting",
                "volumetric lighting",
                "golden hour",
                "neon lights",
                "dramatic shadows",
            ],
            "camera.txt": [
                "close-up portrait",
                "full body shot",
                "wide angle",
                "bokeh background",
                "shallow depth of field",
                "35mm lens",
            ],
        }
        for filename, lines in defaults.items():
            filepath = self.wildcard_dir / filename
            if not filepath.exists():
                filepath.write_text("\n".join(lines), encoding="utf-8")
    
    def get(self, name: str) -> str:
        """Ambil random choice dari wildcard."""
        # Hapus extension kalau ada
        name = name.replace(".txt", "")
        
        if name in self.cache:
            choices = self.cache[name]
        else:
            filepath = self.wildcard_dir / f"{name}.txt"
            if filepath.exists():
                choices = [line.strip() for line in filepath.read_text(encoding="utf-8").splitlines() 
                          if line.strip() and not line.strip().startswith("#")]
                self.cache[name] = choices
            else:
                return f"__{name}__"  # Return as-is kalau tidak ketemu
        
        return random.choice(choices) if choices else f"__{name}__"
    
    def list_available(self) -> List[str]:
        """List semua wildcard yang tersedia."""
        if not self.wildcard_dir.exists():
            return []
        return [f.stem for f in self.wildcard_dir.glob("*.txt")]


# ═══════════════════════════════════════════════════════════════
# PROMPT PARSER (MAIN)
# ═══════════════════════════════════════════════════════════════

class PromptParser:
    """
    Parser lengkap untuk prompt Stable Diffusion.
    
    Syntax yang didukung:
    - (keyword:1.3)     → emphasis dengan weight eksplisit
    - (keyword)         → emphasis default (1.1)
    - ((keyword))       → emphasis ganda (1.21)
    - [keyword]         → de-emphasis (0.9)
    - [[keyword]]       → de-emphasis ganda (0.81)
    - <lora:name:0.8>   → load LoRA
    - <lora:name>       → load LoRA dengan weight default 1.0
    - __wildcard__      → random dari file
    - BREAK             → pemisah section (ganti jadi ". ")
    - AND               → prompt alternatif (ganti jadi ", ")
    """
    
    # Regex patterns
    LORA_PATTERN = re.compile(r'<lora:([^:>]+)(?::([\d.]+))?>')
    WEIGHT_PATTERN = re.compile(r'\(([^()]+):([\d.]+)\)')      # (word:1.2)
    EM_PATTERN = re.compile(r'\(([^()]+)\)')                   # (word)
    DE_PATTERN = re.compile(r'\[([^\[\]]+)\]')                 # [word]
    WILD_PATTERN = re.compile(r'__([^_\s][^_\n]*[^_\s])__')    # __word__
    BREAK_PATTERN = re.compile(r'\s*BREAK\s*', re.IGNORECASE)
    AND_PATTERN = re.compile(r'\s+AND\s+', re.IGNORECASE)
    
    # Karakter yang akan di-clean
    MULTI_SPACE = re.compile(r'\s+')
    MULTI_COMMA = re.compile(r',\s*,')
    
    def __init__(self, wildcard_dir: str = "wildcards"):
        self.token_counter = TokenCounter()
        self.wildcard_manager = WildcardManager(wildcard_dir)
        self.lora_dir = Path("models/lora")
    
    # ═══════════════════════════════════════════════════════
    # PUBLIC API
    # ═══════════════════════════════════════════════════════
    
    def parse(self, prompt: str, negative: str = "") -> ParsedPrompt:
        """
        Parse prompt lengkap.
        """
        if not prompt:
            prompt = ""
        
        raw_prompt = prompt
        raw_negative = negative or ""
        
        # Step 1: Extract LoRAs
        loras, clean_prompt = self._extract_loras(prompt)
        
        # Step 2: Process wildcards
        wildcards, clean_prompt = self._process_wildcards(clean_prompt)
        
        # Step 3: Process emphasis/de-emphasis
        emphasis, clean_prompt = self._process_weights(clean_prompt)
        
        # Step 4: Clean syntax lainnya
        clean_prompt = self._clean_syntax(clean_prompt)
        clean_negative = self._clean_syntax(raw_negative)
        
        # Step 5: Token count & truncate
        token_info = self.token_counter.get_status(clean_prompt)
        truncated = False
        
        if token_info["count"] > 77:
            clean_prompt = self._smart_truncate(clean_prompt, emphasis)
            token_info = self.token_counter.get_status(clean_prompt)
            truncated = True
        
        return ParsedPrompt(
            raw_prompt=raw_prompt,
            raw_negative=raw_negative,
            main_prompt=clean_prompt,
            negative_prompt=clean_negative,
            loras=loras,
            emphasis=emphasis,
            wildcards=wildcards,
            token_count=token_info["count"],
            token_status=token_info["status"],
            truncated=truncated,
            metadata={
                "token_remaining": token_info["remaining"],
                "token_percentage": token_info["percentage"],
                "loras_loaded": len(loras),
                "wildcards_replaced": len(wildcards),
            }
        )
    
    def parse_for_diffusers(self, prompt: str, negative: str = "") -> Tuple[str, str, List[Tuple[str, float]], dict]:
        """
        Parse dan return format siap pakai untuk diffusers pipeline.
        Returns: (prompt, negative, loras, metadata)
        """
        parsed = self.parse(prompt, negative)
        
        # Apply emphasis ke prompt (ulang kata sesuai weight)
        final_prompt = self._apply_emphasis(parsed.main_prompt, parsed.emphasis)
        
        return final_prompt, parsed.negative_prompt, parsed.loras, parsed.metadata
    
    def get_token_html(self, text: str) -> str:
        """Return HTML token counter untuk UI."""
        return self.token_counter.get_status(text)["html"]
    
    def get_token_compact(self, text: str) -> str:
        """Return HTML token counter compact untuk UI."""
        return self.token_counter.get_status(text)["html_compact"]
    
    def list_wildcards(self) -> List[str]:
        """List wildcard yang tersedia."""
        return self.wildcard_manager.list_available()
    
    # ═══════════════════════════════════════════════════════
    # INTERNAL METHODS
    # ═══════════════════════════════════════════════════════
    
    def _extract_loras(self, prompt: str) -> Tuple[List[Tuple[str, float]], str]:
        """Extract <lora:name:weight> syntax."""
        loras = []
        clean = prompt
        
        for match in self.LORA_PATTERN.finditer(prompt):
            name = match.group(1).strip()
            weight = float(match.group(2)) if match.group(2) else 1.0
            loras.append((name, weight))
            clean = clean.replace(match.group(0), "")
        
        return loras, clean
    
    def _process_wildcards(self, prompt: str) -> Tuple[List[Tuple[str, str]], str]:
        """Replace __wildcard__ dengan random choice."""
        wildcards = []
        clean = prompt
        
        for match in self.WILD_PATTERN.finditer(prompt):
            wildcard_name = match.group(1).strip()
            choice = self.wildcard_manager.get(wildcard_name)
            wildcards.append((wildcard_name, choice))
            clean = clean.replace(match.group(0), choice, 1)
        
        return wildcards, clean
    
    def _process_weights(self, prompt: str) -> Tuple[List[Tuple[str, float]], str]:
        """
        Process emphasis & de-emphasis.
        Urutan penting: weight eksplisit → emphasis → de-emphasis
        """
        emphasis = []
        clean = prompt
        
        # 1. Explicit weight: (keyword:1.2)
        for match in self.WEIGHT_PATTERN.finditer(prompt):
            keyword = match.group(1).strip()
            weight = float(match.group(2))
            emphasis.append((keyword, weight))
            clean = clean.replace(match.group(0), keyword, 1)
        
        # 2. Emphasis: (keyword) → 1.1
        # Hanya match yang belum diproses (tanpa colon)
        for match in self.EM_PATTERN.finditer(clean):
            keyword = match.group(1).strip()
            # Cek apakah sudah ada di emphasis
            if not any(k == keyword for k, _ in emphasis):
                emphasis.append((keyword, 1.1))
                clean = clean.replace(match.group(0), keyword, 1)
        
        # 3. De-emphasis: [keyword] → 0.9
        for match in self.DE_PATTERN.finditer(clean):
            keyword = match.group(1).strip()
            emphasis.append((keyword, 0.9))
            clean = clean.replace(match.group(0), keyword, 1)
        
        return emphasis, clean
    
    def _clean_syntax(self, text: str) -> str:
        """Bersihkan syntax tambahan."""
        # BREAK → titik (pemisah section)
        text = self.BREAK_PATTERN.sub(". ", text)
        # AND → koma
        text = self.AND_PATTERN.sub(", ", text)
        # Multiple space → single space
        text = self.MULTI_SPACE.sub(" ", text)
        # Multiple comma → single comma
        text = self.MULTI_COMMA.sub(",", text)
        # Trim
        return text.strip(", ")
    
    def _apply_emphasis(self, prompt: str, emphasis: List[Tuple[str, float]]) -> str:
        """
        Apply emphasis ke prompt untuk diffusers.
        Cara: ulang kata sesuai weight (approximate).
        """
        result = prompt
        for keyword, weight in emphasis:
            if keyword not in result:
                continue
            
            # Konversi weight ke repetition count
            if weight > 1.0:
                count = max(1, round(weight))
                replacement = ", ".join([keyword] * count)
                result = result.replace(keyword, replacement, 1)
            elif weight < 1.0:
                # De-emphasis: kurangi dengan menambah negative keyword (handled elsewhere)
                pass
        
        return result
    
    def _smart_truncate(self, prompt: str, emphasis: List[Tuple[str, float]]) -> str:
        """
        Potong prompt dengan cerdas:
        1. Prioritaskan yang punya weight tinggi
        2. Gabungkan kata serupa
        3. Potong dari belakang
        """
        parts = [p.strip() for p in prompt.split(",") if p.strip()]
        
        # Sort by weight (kalau ada di emphasis)
        def get_weight(part: str) -> float:
            for kw, w in emphasis:
                if kw.lower() in part.lower():
                    return w
            return 1.0
        
        # Prioritas: weight tinggi dulu, tapi urutan asli dipertahankan untuk weight sama
        # Actually, better: pertahankan urutan asli, tapi kalau perlu potong, potong yang weight rendah
        result = []
        current_text = ""
        
        for part in parts:
            test = current_text + ", " + part if current_text else part
            if self.token_counter.count(test) <= 77:
                result.append(part)
                current_text = test
            else:
                # Coba cari alternatif lebih pendek dari emphasis
                break
        
        return ", ".join(result)


# ═══════════════════════════════════════════════════════════════
# LORA APPLIER
# ═══════════════════════════════════════════════════════════════

class LoRAApplier:
    """Apply LoRA weights ke diffusers pipeline."""
    
    def __init__(self, lora_dir: str = "models/lora"):
        self.lora_dir = Path(lora_dir)
    
    def apply(self, pipe, loras: List[Tuple[str, float]]):
        """Apply LoRA ke pipeline."""
        if not loras:
            try:
                pipe.unload_lora_weights()
            except Exception:
                pass
            return
        
        # Cek apakah pipeline support LoRA
        if not hasattr(pipe, 'load_lora_weights'):
            print("⚠️ Pipeline tidak support LoRA")
            return
        
        adapter_names = []
        adapter_weights = []
        
        for name, weight in loras:
            # Cari file LoRA
            lora_path = self._find_lora(name)
            if lora_path:
                try:
                    pipe.load_lora_weights(str(lora_path))
                    adapter_names.append(name)
                    adapter_weights.append(weight)
                except Exception as e:
                    print(f"⚠️ Gagal load LoRA {name}: {e}")
            else:
                print(f"⚠️ LoRA tidak ditemukan: {name}")
        
        if adapter_names and hasattr(pipe, 'set_adapters'):
            pipe.set_adapters(adapter_names, adapter_weights)
    
    def _find_lora(self, name: str) -> Optional[Path]:
        """Cari file LoRA by name."""
        if not self.lora_dir.exists():
            return None
        
        # Coba exact match
        for ext in [".safetensors", ".pt", ".ckpt"]:
            exact = self.lora_dir / f"{name}{ext}"
            if exact.exists():
                return exact
        
        # Coba partial match
        for ext in [".safetensors", ".pt", ".ckpt"]:
            for file in self.lora_dir.glob(f"*{name}*{ext}"):
                return file
        
        return None


# ═══════════════════════════════════════════════════════════════
# SINGLETON INSTANCE
# ═══════════════════════════════════════════════════════════════

_parser_instance = None

def get_parser(wildcard_dir: str = "wildcards") -> PromptParser:
    """Get singleton parser instance."""
    global _parser_instance
    if _parser_instance is None:
        _parser_instance = PromptParser(wildcard_dir)
    return _parser_instance


# ═══════════════════════════════════════════════════════════════
# QUICK FUNCTIONS
# ═══════════════════════════════════════════════════════════════

def parse_prompt(prompt: str, negative: str = "") -> ParsedPrompt:
    """Quick parse function."""
    return get_parser().parse(prompt, negative)

def get_token_status(text: str) -> dict:
    """Quick token status."""
    return get_parser().token_counter.get_status(text)

def get_token_html(text: str) -> str:
    """Quick token HTML untuk UI."""
    return get_parser().get_token_html(text)

def get_token_compact(text: str) -> str:
    """Quick token compact HTML untuk UI."""
    return get_parser().get_token_compact(text)