"""Engineering disciplines, and how relevant each one is to the candidate.

Relevance is computed from the approved facts, never assumed:
    core      >= 2 'evidence' skills verified in the facts
    adjacent  1 evidence skill, or >= 2 transferable skills, or the degree field supports it
    none      otherwise (no searches are generated for it)

Each discipline has German + English search terms and title patterns used to
classify vacancies. The list is broad on purpose; the profile decides what is used.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from careerpilot.matching.profile import CandidateProfile


@dataclass(frozen=True)
class Discipline:
    key: str
    name: str
    title: re.Pattern                 # matches job titles / descriptions of this field
    terms_de: tuple[str, ...]
    terms_en: tuple[str, ...]
    evidence: tuple[str, ...]         # taxonomy skills that show direct experience
    transferable: tuple[str, ...] = ()
    degree_fields: tuple[str, ...] = ()   # degree fields (education.py) that support it


def _rx(pattern: str) -> re.Pattern:
    return re.compile(pattern, re.IGNORECASE)


DISCIPLINES: list[Discipline] = [
    Discipline("electrical", "Electrical Engineering",
               _rx(r"elektrotechn\w*|electrical engineer\w*|elektroingenieur|elektroniker"),
               ("Elektrotechnik",), ("Electrical Engineering",),
               ("analog", "lab_equipment", "soldering", "adc"), ("matlab",), ("electrical",)),
    Discipline("electronics_hw", "Electronics / Hardware Design",
               _rx(r"elektronik\w*|electronic\w*|hardware\w*|schaltung\w*|circuit|\bpcb\b|"
                   r"leiterplatt\w*|baugruppe"),
               ("Hardwareentwicklung", "Elektronikentwicklung"),
               ("Hardware Engineering", "Electronics"),
               ("analog", "adc", "soldering", "lab_equipment", "pcb", "microcontroller"),
               ("c",), ("electronics", "electrical")),
    Discipline("embedded", "Embedded Systems / Software",
               _rx(r"embedded|eingebettet\w*|firmware|mikrocontroller|microcontroller|\bmcu\b"),
               ("Embedded Software", "Embedded Systems"), ("Embedded Software", "Embedded Systems"),
               ("c", "microcontroller", "bare_metal", "uart", "arm", "rtos"),
               ("python", "git"), ("embedded",)),
    Discipline("fpga_digital", "FPGA / SoC / Digital Design",
               _rx(r"\bfpga|vhdl|verilog|\bsoc\b|\basic\b|digital design|digitaltechnik|"
                   r"chip ?design|rtl"),
               ("FPGA", "Digitaltechnik"), ("FPGA", "Digital Design"),
               ("fpga", "vhdl", "soc", "xilinx_tools", "axi"), ("c",), ("embedded", "electronics")),
    Discipline("automotive", "Automotive E/E",
               _rx(r"automotive|fahrzeug\w*|\bkfz\b|steuerger\w*|\becus?\b|e/e|vehicle|"
                   r"powertrain|antrieb\w*|adas"),
               ("Fahrzeugelektronik", "Automotive"), ("Automotive",),
               ("can", "lin", "flexray", "uds", "autosar", "adas", "powertrain", "ethernet"),
               ("hil", "dspace")),
    Discipline("test_validation", "Test / Verification / Validation",
               _rx(r"\btest\w*|validier\w*|validation|verifi\w*|prüf\w*|absicherung|"
                   r"\bqa\b|qualitätssicherung|quality assurance"),
               ("Test Validierung", "Testautomatisierung"), ("Test Validation", "Test Automation"),
               ("test_automation", "hil", "sil", "dspace", "requirements", "istqb", "inca"),
               ("python", "ci_cd", "jira_confluence")),
    Discipline("functional_safety", "Functional Safety / Reliability",
               _rx(r"funktionale\w* sicherheit|functional safety|\bsafety\b|reliability|"
                   r"zuverlässigkeit|\bfmea\b|iso ?26262|\bsotif\b"),
               ("Funktionale Sicherheit",), ("Functional Safety",),
               ("iso26262", "fmea", "fta", "hazard_analysis", "aspice"), ("requirements",)),
    Discipline("systems_eng", "Systems / Requirements Engineering",
               _rx(r"systems? engineer\w*|systemingenieur|systementwickl\w*|requirements?|"
                   r"anforderungsmanagement|\bmbse\b|systemarchitekt\w*"),
               ("Systems Engineering", "Requirements Engineering"),
               ("Systems Engineering", "Requirements Engineering"),
               ("requirements", "doors", "polarion"), ("jira_confluence", "agile")),
    Discipline("control", "Control Systems",
               _rx(r"regelungstechn\w*|regelung|control systems?|controls engineer|"
                   r"control engineer\w*"),
               ("Regelungstechnik",), ("Control Systems",),
               ("matlab", "stateflow", "model_based"), ("c", "python"), ("electrical",)),
    Discipline("model_based", "Model-Based Development / Simulation",
               _rx(r"simulink|model[- ]based|modellbasiert\w*|simulation\w*"),
               ("Simulation", "MATLAB Simulink"), ("Simulink", "Model-Based Development"),
               ("matlab", "stateflow", "model_based", "sil"), ("python",)),
    Discipline("measurement", "Measurement / Instrumentation / Sensors",
               _rx(r"messtechn\w*|measurement|instrumentation|sensor\w*|prüfstand|test bench"),
               ("Messtechnik", "Sensorik"), ("Measurement", "Sensors"),
               ("adc", "lab_equipment", "analog"), ("python", "matlab"), ("electrical",)),
    Discipline("power_electronics", "Power Electronics / Drives",
               _rx(r"leistungselektronik|power electronic\w*|inverter|wechselrichter|"
                   r"umrichter|antriebstechnik|electric drives?"),
               ("Leistungselektronik",), ("Power Electronics",),
               ("analog",), ("lab_equipment", "matlab", "microcontroller"), ("electrical",)),
    Discipline("energy", "Energy Systems / Renewables / E-Mobility",
               _rx(r"energietechn\w*|energy|erneuerbar\w*|renewable|photovolta\w*|\bwind\w*|"
                   r"stromnetz|smart grid|batterie\w*|battery|elektromobilität|e-mobility|"
                   r"ladeinfrastruktur"),
               ("Energietechnik", "Elektromobilität"), ("Energy Systems", "E-Mobility"),
               (), ("analog", "matlab", "lab_equipment"), ("electrical",)),
    Discipline("automation", "Industrial Automation / PLC",
               _rx(r"automatisierung\w*|automation engineer|industrial automation|\bsps\b|"
                   r"\bplc\b|scada"),
               ("Automatisierungstechnik",), ("Industrial Automation",),
               (), ("c", "python", "requirements"), ("electrical",)),
    Discipline("mechatronics", "Mechatronics",
               _rx(r"mechatroni\w*"), ("Mechatronik",), ("Mechatronics",),
               ("microcontroller", "matlab"), ("c", "stateflow"), ("electrical",)),
    Discipline("robotics", "Robotics",
               _rx(r"robot\w*"), ("Robotik",), ("Robotics",),
               ("robotics", "ros"), ("matlab", "c", "python", "microcontroller")),
    Discipline("ai", "AI / Embedded AI / Data",
               _rx(r"\bki\b|\bai\b|künstliche intelligenz|machine learning|deep learning|"
                   r"data scien\w*|edge ai|embedded ai"),
               ("Künstliche Intelligenz",), ("Embedded AI", "Machine Learning"),
               ("machine_learning", "computer_vision"), ("python", "c", "matlab")),
    Discipline("semiconductor", "Semiconductor",
               _rx(r"halbleiter\w*|semiconductor\w*|wafer|mikroelektronik|microelectronic\w*"),
               ("Halbleiter",), ("Semiconductor",),
               ("fpga", "soc", "lab_equipment"), ("analog", "vhdl"), ("electronics",)),
    Discipline("signal_processing", "Signal Processing / RF / Radar",
               _rx(r"signalverarbeitung|signal processing|\bdsp\b|radar|hochfrequenz|\brf\b"),
               ("Signalverarbeitung",), ("Signal Processing",),
               ("adc", "matlab"), ("analog", "fpga", "python"), ("electronics",)),
    Discipline("communications", "Communications Engineering",
               _rx(r"nachrichtentechn\w*|kommunikationstechn\w*|communications? engineer\w*|"
                   r"telecommunication\w*|mobilfunk|\b5g\b|netzwerktechn\w*"),
               ("Nachrichtentechnik",), ("Communications Engineering",),
               ("ethernet", "can", "uart"), ("spi_i2c",), ("electronics",)),
    Discipline("software", "Software Engineering",
               _rx(r"softwareentwickl\w*|software engineer\w*|software developer|"
                   r"programmier\w*"),
               ("Softwareentwicklung",), ("Software Engineering",),
               ("python", "c", "git", "ci_cd"), ("agile", "jira_confluence")),
    Discipline("research", "Research & Development",
               _rx(r"forschung\w*|research|\bf&e\b|\br&d\b|wissenschaftlich\w*"),
               ("Forschung Elektrotechnik",), ("Research Engineering",),
               (), ("matlab", "python", "vhdl", "analog"), ("electrical", "embedded")),
]
BY_KEY = {d.key: d for d in DISCIPLINES}


def relevance(profile: CandidateProfile) -> dict[str, tuple[str, list[str]]]:
    """discipline key -> (core|adjacent|none, reasons)."""
    out = {}
    have = {k for k, ev in profile.skills.items() if ev.credit >= 0.5}
    for d in DISCIPLINES:
        ev = [s for s in d.evidence if s in have]
        tr = [s for s in d.transferable if s in have]
        deg = [f for f in d.degree_fields if f in profile.degree_fields]
        if len(ev) >= 2:
            level = "core"
        elif ev or len(tr) >= 2 or deg:
            level = "adjacent"
        else:
            level = "none"
        reasons = ([f"verified: {', '.join(ev)}"] if ev else []) + \
                  ([f"transferable: {', '.join(tr)}"] if tr else []) + \
                  ([f"degree: {', '.join(deg)}"] if deg else [])
        out[d.key] = (level, reasons)
    return out


def classify_disciplines(title: str, description: str = "") -> list[str]:
    """Disciplines of a vacancy: title matches first, then the description."""
    in_title = [d.key for d in DISCIPLINES if d.title.search(title or "")]
    if in_title:
        return in_title
    hits = [(len(d.title.findall(description or "")), d.key) for d in DISCIPLINES]
    return [k for n, k in sorted(hits, reverse=True) if n >= 2][:2]
