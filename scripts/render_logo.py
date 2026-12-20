"""Development-time conversion of the supplied RIT mark into terminal pixels."""
from pathlib import Path
from PIL import Image

SOURCE = Path('assets/branding/rit_logo.jpeg')
OUTPUT = Path('assets/terminal')
OUTPUT.mkdir(parents=True, exist_ok=True)
image = Image.open(SOURCE).convert('RGB')


def color(rgb, dark, x, y, width, height):
    r, g, b = rgb
    if min(rgb) > 238:
        ox=x*image.width/width; oy=y*image.height/height
        inside=((ox-202)/174)**2 + ((oy-204)/174)**2 < .9
        return (245, 247, 249) if inside else None
    if max(rgb) < 65: return (236, 240, 245) if dark else (18, 26, 34)
    if r > 175 and r > g * 1.35 and g > b * 1.1: return (255, 145, 45)
    if b > r + 18 and b > g + 10 and g > 55: return (max(10,int(r*.55)), max(45,int(g*.72)), max(105,int(b*.95)))
    return rgb


def render(width, dark, mode):
    # Two source rows per terminal cell compensate for character aspect ratio.
    height = max(2, round(width * image.height / image.width))
    if height % 2: height += 1
    small = image.resize((width, height), Image.Resampling.LANCZOS)
    bg = (13, 20, 30) if dark else (255, 255, 255)
    result = []
    for y in range(0, height, 2):
        line = ''
        for x in range(width):
            top = color(small.getpixel((x, y)), dark, x, y, width, height)
            bottom = color(small.getpixel((x, y + 1)), dark, x, y + 1, width, height)
            if top is None and bottom is None:
                line += '\x1b[0m '
                continue
            if mode == 'mono':
                line += '█' if top and bottom else '▀' if top else '▄'
                continue
            top = top or bg
            bottom = bottom or bg
            if mode == '256':
                def nearest(c): return 16 + 36 * round(c[0] / 255 * 5) + 6 * round(c[1] / 255 * 5) + round(c[2] / 255 * 5)
                line += f'\x1b[38;5;{nearest(top)};48;5;{nearest(bottom)}m▀'
            else:
                line += f'\x1b[38;2;{top[0]};{top[1]};{top[2]};48;2;{bottom[0]};{bottom[1]};{bottom[2]}m▀'
        result.append(line.rstrip() + '\x1b[0m')
    return '\n'.join(result) + '\n'

for width, label in ((64, 'wide'), (48, 'standard'), (32, 'narrow')):
    for dark in (True, False):
        theme = 'dark' if dark else 'light'
        for mode in ('truecolor', '256', 'mono'):
            (OUTPUT / f'rit-{label}-{theme}-{mode}.ans').write_text(render(width, dark, mode))
