"""Générateur de code QR autonome (mode octets, versions 1 à 40).

Aucune dépendance externe. Produit une matrice de modules, un SVG ou un PNG.
Écrit d'après la spécification ISO/IEC 18004 ; validé en test avec le
décodeur d'OpenCV (voir tests/test_qr.py).
"""

from __future__ import annotations

import io

ECC_LEVELS = {"L": 0, "M": 1, "Q": 2, "H": 3}
_FORMAT_BITS = {"L": 1, "M": 0, "Q": 3, "H": 2}

_ECC_CODEWORDS_PER_BLOCK = {
    "L": [-1, 7, 10, 15, 20, 26, 18, 20, 24, 30, 18, 20, 24, 26, 30, 22, 24, 28, 30, 28, 28, 28, 28, 30, 30, 26, 28, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30],
    "M": [-1, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26, 30, 22, 22, 24, 24, 28, 28, 26, 26, 26, 26, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28],
    "Q": [-1, 13, 22, 18, 26, 18, 24, 18, 22, 20, 24, 28, 26, 24, 20, 30, 24, 28, 28, 26, 30, 28, 30, 30, 30, 30, 28, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30],
    "H": [-1, 17, 28, 22, 16, 22, 28, 26, 26, 24, 28, 24, 28, 22, 24, 24, 30, 28, 28, 26, 28, 30, 24, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30],
}
_NUM_ERROR_CORRECTION_BLOCKS = {
    "L": [-1, 1, 1, 1, 1, 1, 2, 2, 2, 2, 4, 4, 4, 4, 4, 6, 6, 6, 6, 7, 8, 8, 9, 9, 10, 12, 12, 12, 13, 14, 15, 16, 17, 18, 19, 19, 20, 21, 22, 24, 25],
    "M": [-1, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5, 5, 8, 9, 9, 10, 10, 11, 13, 14, 16, 17, 17, 18, 20, 21, 23, 25, 26, 28, 29, 31, 33, 35, 37, 38, 40, 43, 45, 47, 49],
    "Q": [-1, 1, 1, 2, 2, 4, 4, 6, 6, 8, 8, 8, 10, 12, 16, 12, 17, 16, 18, 21, 20, 23, 23, 25, 27, 29, 34, 34, 35, 38, 40, 43, 45, 48, 51, 53, 56, 59, 62, 65, 68],
    "H": [-1, 1, 1, 2, 4, 4, 4, 5, 6, 8, 8, 11, 11, 16, 16, 18, 16, 19, 21, 25, 25, 25, 34, 30, 32, 35, 37, 40, 42, 45, 48, 51, 54, 57, 60, 63, 66, 70, 74, 77, 81],
}


def _raw_data_modules(ver: int) -> int:
    result = (16 * ver + 128) * ver + 64
    if ver >= 2:
        num_align = ver // 7 + 2
        result -= (25 * num_align - 10) * num_align - 55
        if ver >= 7:
            result -= 36
    return result


def _data_codewords(ver: int, ecl: str) -> int:
    return (_raw_data_modules(ver) // 8
            - _ECC_CODEWORDS_PER_BLOCK[ecl][ver] * _NUM_ERROR_CORRECTION_BLOCKS[ecl][ver])


def _gf_multiply(x: int, y: int) -> int:
    z = 0
    for i in reversed(range(8)):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        z ^= ((y >> i) & 1) * x
    return z


def _rs_divisor(degree: int) -> list[int]:
    result = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            result[j] = _gf_multiply(result[j], root)
            if j + 1 < degree:
                result[j] ^= result[j + 1]
        root = _gf_multiply(root, 0x02)
    return result


def _rs_remainder(data: list[int], divisor: list[int]) -> list[int]:
    result = [0] * len(divisor)
    for b in data:
        factor = b ^ result.pop(0)
        result.append(0)
        for i, coef in enumerate(divisor):
            result[i] ^= _gf_multiply(coef, factor)
    return result


def _bit(value: int, i: int) -> bool:
    return ((value >> i) & 1) != 0


class QrCode:
    """Matrice d'un code QR. `modules[y][x]` vaut True pour un module foncé."""

    def __init__(self, ver: int, ecl: str, data_codewords: list[int], mask: int = -1):
        self.version = ver
        self.ecl = ecl
        self.size = ver * 4 + 17
        n = self.size
        self.modules = [[False] * n for _ in range(n)]
        self._is_function = [[False] * n for _ in range(n)]

        self._draw_function_patterns()
        all_codewords = self._add_ecc_and_interleave(data_codewords)
        self._draw_codewords(all_codewords)

        if mask == -1:
            best = None
            for m in range(8):
                self._apply_mask(m)
                self._draw_format_bits(m)
                penalty = self._penalty()
                if best is None or penalty < best[0]:
                    best = (penalty, m)
                self._apply_mask(m)  # annule le masque
            mask = best[1]
        self.mask = mask
        self._apply_mask(mask)
        self._draw_format_bits(mask)
        self._is_function = []

    # -- construction -----------------------------------------------------

    def _set_function(self, x: int, y: int, dark: bool) -> None:
        self.modules[y][x] = dark
        self._is_function[y][x] = True

    def _draw_function_patterns(self) -> None:
        n = self.size
        for i in range(n):
            self._set_function(6, i, i % 2 == 0)
            self._set_function(i, 6, i % 2 == 0)
        self._draw_finder(3, 3)
        self._draw_finder(n - 4, 3)
        self._draw_finder(3, n - 4)
        positions = self._alignment_positions()
        count = len(positions)
        for i in range(count):
            for j in range(count):
                if not ((i == 0 and j == 0) or (i == 0 and j == count - 1) or (i == count - 1 and j == 0)):
                    self._draw_alignment(positions[i], positions[j])
        self._draw_format_bits(0)
        self._draw_version()

    def _draw_format_bits(self, mask: int) -> None:
        data = _FORMAT_BITS[self.ecl] << 3 | mask
        rem = data
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        bits = (data << 10 | rem) ^ 0x5412
        n = self.size
        for i in range(0, 6):
            self._set_function(8, i, _bit(bits, i))
        self._set_function(8, 7, _bit(bits, 6))
        self._set_function(8, 8, _bit(bits, 7))
        self._set_function(7, 8, _bit(bits, 8))
        for i in range(9, 15):
            self._set_function(14 - i, 8, _bit(bits, i))
        for i in range(0, 8):
            self._set_function(n - 1 - i, 8, _bit(bits, i))
        for i in range(8, 15):
            self._set_function(8, n - 15 + i, _bit(bits, i))
        self._set_function(8, n - 8, True)

    def _draw_version(self) -> None:
        if self.version < 7:
            return
        rem = self.version
        for _ in range(12):
            rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
        bits = self.version << 12 | rem
        n = self.size
        for i in range(18):
            bit = _bit(bits, i)
            a = n - 11 + i % 3
            b = i // 3
            self._set_function(a, b, bit)
            self._set_function(b, a, bit)

    def _draw_finder(self, cx: int, cy: int) -> None:
        n = self.size
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                dist = max(abs(dx), abs(dy))
                xx, yy = cx + dx, cy + dy
                if 0 <= xx < n and 0 <= yy < n:
                    self._set_function(xx, yy, dist not in (2, 4))

    def _draw_alignment(self, cx: int, cy: int) -> None:
        for dy in range(-2, 3):
            for dx in range(-2, 3):
                self._set_function(cx + dx, cy + dy, max(abs(dx), abs(dy)) != 1)

    def _alignment_positions(self) -> list[int]:
        ver = self.version
        if ver == 1:
            return []
        num_align = ver // 7 + 2
        step = 26 if ver == 32 else (ver * 4 + num_align * 2 + 1) // (num_align * 2 - 2) * 2
        result = [self.size - 7 - i * step for i in range(num_align - 1)] + [6]
        return list(reversed(result))

    def _add_ecc_and_interleave(self, data: list[int]) -> list[int]:
        ver, ecl = self.version, self.ecl
        num_blocks = _NUM_ERROR_CORRECTION_BLOCKS[ecl][ver]
        block_ecc_len = _ECC_CODEWORDS_PER_BLOCK[ecl][ver]
        raw_codewords = _raw_data_modules(ver) // 8
        num_short_blocks = num_blocks - raw_codewords % num_blocks
        short_block_len = raw_codewords // num_blocks

        blocks = []
        divisor = _rs_divisor(block_ecc_len)
        k = 0
        for i in range(num_blocks):
            dat = data[k: k + short_block_len - block_ecc_len + (0 if i < num_short_blocks else 1)]
            k += len(dat)
            ecc = _rs_remainder(dat, divisor)
            if i < num_short_blocks:
                dat = dat + [0]
            blocks.append(dat + ecc)

        result = []
        for i in range(len(blocks[0])):
            for j, block in enumerate(blocks):
                if i != short_block_len - block_ecc_len or j >= num_short_blocks:
                    result.append(block[i])
        return result

    def _draw_codewords(self, data: list[int]) -> None:
        n = self.size
        i = 0
        right = n - 1
        while right >= 1:
            if right == 6:
                right = 5
            for vert in range(n):
                for j in range(2):
                    x = right - j
                    upward = ((right + 1) & 2) == 0
                    y = n - 1 - vert if upward else vert
                    if not self._is_function[y][x] and i < len(data) * 8:
                        self.modules[y][x] = _bit(data[i >> 3], 7 - (i & 7))
                        i += 1
            right -= 2

    def _apply_mask(self, mask: int) -> None:
        n = self.size
        for y in range(n):
            for x in range(n):
                if mask == 0:
                    invert = (x + y) % 2 == 0
                elif mask == 1:
                    invert = y % 2 == 0
                elif mask == 2:
                    invert = x % 3 == 0
                elif mask == 3:
                    invert = (x + y) % 3 == 0
                elif mask == 4:
                    invert = (x // 3 + y // 2) % 2 == 0
                elif mask == 5:
                    invert = x * y % 2 + x * y % 3 == 0
                elif mask == 6:
                    invert = (x * y % 2 + x * y % 3) % 2 == 0
                else:
                    invert = ((x + y) % 2 + x * y % 3) % 2 == 0
                if invert and not self._is_function[y][x]:
                    self.modules[y][x] = not self.modules[y][x]

    def _penalty(self) -> int:
        n = self.size
        m = self.modules
        score = 0
        # Règle 1 : séries de modules identiques (lignes puis colonnes)
        for transpose in (False, True):
            for a in range(n):
                run_color = None
                run_len = 0
                for b in range(n):
                    color = m[b][a] if transpose else m[a][b]
                    if color == run_color:
                        run_len += 1
                        if run_len == 5:
                            score += 3
                        elif run_len > 5:
                            score += 1
                    else:
                        run_color, run_len = color, 1
        # Règle 2 : blocs 2x2
        for y in range(n - 1):
            for x in range(n - 1):
                if m[y][x] == m[y][x + 1] == m[y + 1][x] == m[y + 1][x + 1]:
                    score += 3
        # Règle 3 : motifs ressemblant à un repère
        pat_a = [True, False, True, True, True, False, True, False, False, False, False]
        pat_b = list(reversed(pat_a))
        for transpose in (False, True):
            for a in range(n):
                line = [m[b][a] if transpose else m[a][b] for b in range(n)]
                for start in range(n - 10):
                    window = line[start:start + 11]
                    if window == pat_a or window == pat_b:
                        score += 40
        # Règle 4 : équilibre noir / blanc
        dark = sum(1 for row in m for v in row if v)
        total = n * n
        k = (abs(dark * 20 - total * 10) + total - 1) // total - 1
        score += max(k, 0) * 10
        return score

    # -- sorties ----------------------------------------------------------

    def to_svg(self, border: int = 4, dark: str = "#0C2A21", light: str = "#FFFFFF") -> str:
        n = self.size
        parts = []
        for y in range(n):
            x = 0
            while x < n:
                if self.modules[y][x]:
                    start = x
                    while x < n and self.modules[y][x]:
                        x += 1
                    parts.append(f"M{start + border},{y + border}h{x - start}v1h-{x - start}z")
                else:
                    x += 1
        dim = n + border * 2
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {dim} {dim}" '
            f'shape-rendering="crispEdges" role="img" aria-label="Code QR">'
            f'<rect width="100%" height="100%" fill="{light}"/>'
            f'<path d="{" ".join(parts)}" fill="{dark}"/></svg>'
        )

    def to_png(self, scale: int = 10, border: int = 4) -> bytes:
        from PIL import Image

        n = self.size
        dim = (n + border * 2) * scale
        img = Image.new("L", (dim, dim), 255)
        px = img.load()
        for y in range(n):
            for x in range(n):
                if self.modules[y][x]:
                    for dy in range(scale):
                        for dx in range(scale):
                            px[(x + border) * scale + dx, (y + border) * scale + dy] = 0
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        return buf.getvalue()


def encode_text(text: str, ecl: str = "M") -> QrCode:
    """Encode `text` (UTF-8, mode octets) avec la plus petite version possible."""
    data = text.encode("utf-8")
    for ver in range(1, 41):
        count_bits = 8 if ver <= 9 else 16
        capacity_bits = _data_codewords(ver, ecl) * 8
        needed = 4 + count_bits + len(data) * 8
        if needed <= capacity_bits:
            bits: list[int] = []

            def append(value: int, length: int) -> None:
                for i in reversed(range(length)):
                    bits.append((value >> i) & 1)

            append(0b0100, 4)
            append(len(data), count_bits)
            for byte in data:
                append(byte, 8)
            append(0, min(4, capacity_bits - len(bits)))
            append(0, -len(bits) % 8)
            pad = 0xEC
            while len(bits) < capacity_bits:
                append(pad, 8)
                pad ^= 0xEC ^ 0x11
            codewords = [0] * (len(bits) // 8)
            for i, b in enumerate(bits):
                codewords[i >> 3] |= b << (7 - (i & 7))
            return QrCode(ver, ecl, codewords)
    raise ValueError("Texte trop long pour un code QR")
