"""Guess what kind of work a project is.

Each project gets points from its folder name, its session titles, the types of
file Claude wrote and the libraries those files use. The type with the most
points wins. It is a guess, so the dashboard lets you change it.
"""
import re

TYPES = {
    "software": "Software development",
    "analysis": "Data analysis",
    "hardware": "Hardware development",
    "firmware": "Hardware programming",
    "research": "Scientific research",
    "writing": "Writing and other",
}

_NAMES = {
    "software": r"\bapps?\b|suite|\bgui\b|\btools?\b|library|package|\bapi\b|website|dashboard|\bcli\b|plugin|refactor|\bbugs?\b|\bui\b|install|release",
    "analysis": r"analy[sz]|\bfit(s|ting)?\b|\bdata\b|histogram|calibrat|measurement|msmt|spectr|\bplots?\b|characteri[sz]|\btesting\b|afterpuls|\bnoise\b|\bIV\b",
    "hardware": r"\bpcbs?\b|kicad|schematic|circuit|amplifier|attenuator|feedthrough|connector|enclosure|\bcad\b|spice|op-?amp|current.?source|\bfootprint|\blayout\b|\brev ?[a-d]\b|\bbom\b|multiplexer|\btrap\b|solder",
    "firmware": r"firmware|fpga|verilog|red.?pit[ai]|arduino|raspberry|retropi|controller|\bdriver|\bserial\b|\bdaq\b|microcontroller|\bgpio\b|\bscpi\b|\besp32|stm32",
    "research": r"\bmodel|theor|simulat|lattice|physics|literature|referee|manuscript|\bpapers?\b|derivation|arxiv|journal|monte.?carlo|sensing|formation",
    "writing": r"application|\bletter\b|presentation|slides?\b|updates?\b|\bcv\b|resume|poster|\bemail|proposal|\bthesis",
}
_TEXT = {
    "software": r"\b(?:import|from) (?:flask|django|fastapi|tkinter|PyQt\d|PySide\d|click|pytest|unittest|http\.server)|useState|document\.querySelector|\bQMainWindow\b",
    "analysis": r"\b(?:import|from) (?:pandas|uproot|iminuit|h5py|lmfit)|curve_fit|\.savefig\(|np\.histogram|read_csv|loadtxt",
    "hardware": r"\.subckt\b|\.tran\b|\(kicad_|\bpcbnew\b|gerber|\(footprint\b",
    "firmware": r"\b(?:import|from) (?:serial|pyvisa|RPi|gpiozero|smbus2?|nidaqmx|machine|spidev)\b|digitalWrite|Arduino\.h|posedge|redpitaya|\bHAL_\w+\(",
    "research": r"\\begin\{(?:equation|abstract|align)|\\cite\{|arXiv:|doi\.org|[Mm]onte.?[Cc]arlo|log.?likelihood|solve_ivp|odeint",
    "writing": r"\bpython-pptx\b|\b(?:import|from) (?:pptx|docx)\b|Dear (?:Sir|Dr|Prof|Officer)",
}
_NAMES = {k: re.compile(v, re.I) for k, v in _NAMES.items()}
_TEXT = {k: re.compile(v) for k, v in _TEXT.items()}

_KINDS = {
    "code": "py pyw pyx js jsx ts tsx mjs cjs c cc cpp cxx h hpp cs java go rs rb php swift kt scala jl r m lua pl "
            "sh bash zsh fish ps1 psm1 bat cmd sql html css scss vue svelte ino v sv vh vhd vhdl tcl xdc asm s f f90 "
            "ipynb cmake cu glsl nix",
    "hardware": "kicad_sch kicad_pcb kicad_pro kicad_sym kicad_mod kicad_dru cir sp spice net asc asy sub scad step stp dxf",
    "docs": "md tex txt rst bib cls sty docx",
}
_KIND_OF = {"." + e: kind for kind, exts in _KINDS.items() for e in exts.split()}
_KIND_OF.update({"makefile": "code", "dockerfile": "code"})

# File types that point to one kind of work
_EXT_TYPE = {e: "hardware" for e in _KIND_OF if _KIND_OF[e] == "hardware"}
_EXT_TYPE.update({e: "firmware" for e in (".ino", ".v", ".sv", ".vh", ".vhd", ".vhdl", ".xdc")})
_EXT_TYPE.update({e: "software" for e in (".js", ".ts", ".tsx", ".jsx", ".html", ".css", ".vue")})
_EXT_TYPE.update({".tex": "research", ".bib": "research", ".ipynb": "analysis"})


def file_kind(ext):
    return _KIND_OF.get(ext, "data")


def _hits(patterns, text):
    return ",".join(k for k, p in patterns.items() if p.search(text))


def title_signals(text):
    return _hits(_NAMES, text.replace("_", " ").replace("-", " "))


def text_signals(text):
    return _hits(_TEXT, text)


def guess(name, title_hits, edit_hits, ext_lines):
    """name: folder name; title_hits / edit_hits: lists of signal strings; ext_lines: {ext: lines}."""
    score = dict.fromkeys(TYPES, 0.0)
    for k in filter(None, title_signals(name).split(",")):
        score[k] += 3
    for hits, weight in ((title_hits, 3), (edit_hits, 4)):
        for h in hits:
            for k in filter(None, h.split(",")):
                score[k] += weight / len(hits)
    total = sum(ext_lines.values())
    for ext, lines in ext_lines.items():
        if ext in _EXT_TYPE:
            score[_EXT_TYPE[ext]] += 4 * lines / total
    best = max(score, key=score.get)
    return best if score[best] > 0 else "writing"
