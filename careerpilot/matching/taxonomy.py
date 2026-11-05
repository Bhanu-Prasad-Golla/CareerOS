"""Technical skills recognised in job postings and in career facts.

The SAME patterns are used for both sides, so a skill only counts as yours if
it literally appears in an approved fact. Patterns are case-sensitive unless
wrapped in (?i:...), so that e.g. 'CAN' (bus) does not match the word 'can'.
"""

from __future__ import annotations

import re

# key: (display name, regex)
SKILLS: dict[str, tuple[str, str]] = {
    # --- programming
    "python": ("Python", r"(?i:\bpython\b)"),
    "c": ("C", r"(?<![A-Za-z0-9+#/°.\-])C(?![A-Za-z0-9+#])|(?i:\bembedded[- ]c\b|\bansi[- ]c\b)"),
    "cpp": ("C++", r"(?i:c\+\+)"),
    "csharp": ("C#/.NET", r"C#|(?i:\.net\b)"),
    "java": ("Java", r"(?i:\bjava\b)"),
    "vhdl": ("VHDL", r"(?i:\bvhdl\b)"),
    "verilog": ("Verilog/SystemVerilog", r"(?i:\b(?:system)?verilog\b)"),
    "graphics_api": ("3D graphics APIs (Vulkan / OpenGL / DirectX)",
                     r"(?i:\bvulkan\b|\bopengl\b|\bdirectx\b|\bdirect3d\b|\bwebgl\b|"
                     r"\bshader\w*|rendering)"),
    "big_data": ("Large data volumes / data processing",
                 r"(?i:große\w* datenmengen|big data|large (?:data ?sets|amounts of data|"
                 r"data volumes))"),
    "matlab": ("MATLAB/Simulink", r"(?i:\bmatlab\b|\bsimulink\b)"),
    "stateflow": ("Stateflow", r"(?i:\bstateflow\b)"),
    "labview": ("LabVIEW", r"(?i:\blabview\b)"),
    # --- FPGA / SoC / embedded hardware
    "fpga": ("FPGA", r"(?i:\bfpgas?\b)"),
    "soc": ("SoC / Zynq", r"\bSoCs?\b|(?i:system[- ]on[- ]chip|\bzynq\b|\bmpsoc\b)"),
    "xilinx_tools": ("Xilinx/AMD Vivado/Vitis", r"(?i:\bvivado\b|\bvitis\b|\bxilinx\b)"),
    "quartus": ("Intel/Altera Quartus", r"(?i:\bquartus\b|\baltera\b|intel fpga)"),
    "axi": ("AXI bus", r"\bAXI4?(?:-Lite|-Stream)?\b"),
    "arm": ("ARM Cortex", r"\bARM\b|(?i:\bcortex[- ]?[amr]\d*)"),
    "microcontroller": ("Microcontrollers", r"(?i:mikrocontroller|microcontroller|\bmcus?\b|"
                        r"\batmega\w*|\bavr\b|µc\b)"),
    "stm32": ("STM32", r"(?i:\bstm32\w*)"),
    "aurix": ("Infineon AURIX/TriCore", r"(?i:\baurix\b|\btricore\b)"),
    "bare_metal": ("Bare-metal programming", r"(?i:bare[- ]metal)"),
    "rtos": ("RTOS", r"(?i:\brtos\b|freertos|\bzephyr\b|\bqnx\b|echtzeitbetriebssystem|"
             r"real[- ]time operating)"),
    "embedded_linux": ("Embedded Linux / drivers", r"(?i:embedded[- ]linux|\byocto\b|buildroot|"
                       r"linux[- ]kernel|device[- ]drivers?|gerätetreiber|treiberentwicklung)"),
    "linux": ("Linux", r"(?i:\blinux\b)"),
    "uart": ("UART / serial", r"\bUART\b|(?i:serial communication|serielle kommunikation|"
             r"\brs-?232\b|\brs-?485\b)"),
    "spi_i2c": ("SPI / I2C", r"\bSPI\b|\bI2C\b|\bI²C\b"),
    "adc": ("ADC / data acquisition", r"\bADCs?\b|(?i:analog[- ]to[- ]digital|a/d[- ]wandler)"),
    "analog": ("Analog circuits / signal conditioning",
               r"(?i:analog\w*\s+(?:circuit|schaltung|electronic|elektronik|signal)\w*|"
               r"signal conditioning|signalaufbereitung|schaltungs(?:entwicklung|design)|"
               r"circuit design)"),
    "pcb": ("PCB / circuit board design", r"(?i:\bpcbs?\b|leiterplatte\w*|\baltium\b|\bkicad\b|"
            r"circuit board|platinen\w*|board design|layout design)"),
    "lab_equipment": ("Lab equipment / measurement", r"(?i:oscilloscope|oszilloskop|"
                      r"lab(?:oratory)? (?:equipment|work)|labormessgeräte|logic analy[sz]er|"
                      r"multimeter|messtechnik|measurement (?:equipment|campaigns?|data))"),
    "power_electronics": ("Power electronics / DC-DC converters",
                          r"(?i:power electronic\w*|leistungselektronik|dc-?dc|\bconverters?\b|"
                          r"\binverters?\b|wechselrichter|umrichter|\bbuck\b|\bboost\b)"),
    "battery_systems": ("Battery systems / BMS", r"\bBMS\b|(?i:battery management|"
                        r"batteriemanagement|battery (?:model\w*|systems?))"),
    "circuit_sim": ("Circuit simulation (LTspice / SPICE)", r"(?i:lt-?spice|\bspice\b|pspice)"),
    "soldering": ("Soldering", r"(?i:\bsolder\w*|\blöt\w*)"),
    # --- model-based / automotive software
    "mpc": ("Model predictive control (MPC)",
            r"\bMPC\b|(?i:model[- ]predictive control|modell[- ]?prädiktiv\w*\s+regelung|"
            r"modellprädiktiv\w*)"),
    "control_theory": ("Control engineering / controller design",
                       r"(?i:regelungstechn\w*|control theory|controller design|"
                       r"reglerentwurf|regelungsalgorithm\w*|control algorithm\w*)"),
    "optimization": ("Mathematical optimisation", r"(?i:optimierungsverfahren|"
                     r"mathematical optimi[sz]ation|optimi[sz]ation algorithm\w*)"),
    "model_based": ("Model-based development / code generation",
                    r"(?i:model[- ]based|modellbasiert\w*|code[- ]generation|codegenerierung|"
                    r"embedded coder|targetlink)"),
    "autosar": ("AUTOSAR", r"(?i:\bautosar\b)"),
    "ee_architecture": ("E/E architecture", r"(?i:e/e[- ]archite\w*)"),
    "can": ("CAN / CAN FD", r"\bCAN(?:[- ]?FD)?\b|(?i:\bcan[- ]bus\b)"),
    "lin": ("LIN", r"\bLIN\b"),
    "flexray": ("FlexRay", r"(?i:\bflex[- ]?ray\b)"),
    "ethernet": ("(Automotive) Ethernet", r"(?i:\bethernet\b|\bsome/ip\b|\bdoip\b)"),
    "uds": ("UDS diagnostics", r"\bUDS\b|(?i:iso[- ]?14229|unified diagnostic)"),
    "diagnostics": ("Vehicle diagnostics", r"(?i:\bdiagnos\w*|\bobd\b)"),
    "adas": ("ADAS / automated driving", r"\bADAS\b|(?i:fahrerassistenz\w*|driver assistance|"
             r"autonomous driving|autonomes fahren|automated driving)"),
    "powertrain": ("Powertrain", r"(?i:powertrain|antriebsstrang)"),
    # --- test & validation
    "hil": ("HIL testing", r"\bHIL\b|\bHiL\b|(?i:hardware[- ]in[- ]the[- ]loop)"),
    "sil": ("SIL testing", r"\bS[Ii]L\b(?!\s*-?\s*[1-4])|(?i:software[- ]in[- ]the[- ]loop)"),
    "mil": ("MIL testing", r"\bM[Ii]L\b|(?i:model[- ]in[- ]the[- ]loop)"),
    "dspace": ("dSPACE tools", r"(?i:\bdspace\b|automationdesk|controldesk|\bscalexio\b)"),
    "vector_tools": ("Vector CANoe/CANalyzer", r"(?i:\bcanoe\b|\bcanalyzer\b|\bcanape\b)"),
    "inca": ("ETAS INCA", r"\bINCA\b"),
    "test_automation": ("Test automation", r"(?i:test[- ]?automati\w*|testautomatisierung|"
                        r"automat\w+\s+(?:\S+\s+){0,2}test\w*|automatisierte\w*\s+tests?|"
                        r"keyword[- ]driven)"),
    "requirements": ("Requirements-based testing / engineering",
                     r"(?i:requirements?[- ](?:based|engineering|analysis|management)|"
                     r"anforderungs\w*|traceability|rückverfolgbarkeit|"
                     r"analy[sz]\w+\s+(?:\S+\s+){0,4}requirements)"),
    "doors": ("IBM DOORS", r"(?i:\bdoors\b)"),
    "polarion": ("Polarion", r"(?i:\bpolarion\b)"),
    "istqb": ("ISTQB", r"(?i:\bistqb\b)"),
    "pytest_robot": ("pytest / Robot Framework", r"(?i:\bpytest\b|robot framework)"),
    # --- functional safety & quality
    "iso26262": ("ISO 26262 / functional safety", r"(?i:iso[- ]?26262|funktionale\w* sicherheit|"
                 r"functional safety)"),
    "iec61508": ("IEC 61508", r"(?i:iec[- ]?61508)"),
    "sotif": ("SOTIF (ISO 21448)", r"(?i:iso[- ]?21448|\bsotif\b)"),
    "cybersecurity": ("Automotive cybersecurity (ISO 21434)",
                      r"(?i:iso[- ]?(?:sae[- ]?)?21434|cyber[- ]?security)"),
    "aspice": ("ASPICE", r"(?i:\ba-?spice\b|automotive spice)"),
    "fmea": ("FMEA", r"(?i:\bfmea\b)"),
    "fmeda": ("FMEDA", r"(?i:\bfmeda\b)"),
    "fta": ("Fault Tree Analysis", r"(?i:\bfta\b|fault[- ]tree|fehlerbaum\w*)"),
    "hazard_analysis": ("Hazard analysis (FHA/HARA)",
                        r"(?i:\bhara\b|\bfha\b|hazard (?:analysis|assessment)|gefährdungsanalyse)"),
    # --- tools & methods
    "jira_confluence": ("JIRA / Confluence", r"(?i:\bjira\b|\bconfluence\b)"),
    "git": ("Git", r"(?i:\bgit\b|\bgitlab\b|\bgithub\b|\bbitbucket\b)"),
    "ci_cd": ("CI/CD", r"(?i:ci/cd|continuous (?:integration|delivery|deployment)|"
              r"\bci[- ]pipelines?\b)"),
    "jenkins": ("Jenkins", r"(?i:\bjenkins\b)"),
    "agile": ("Agile / Scrum", r"(?i:\bagil\w*|\bscrum\b|\bkanban\b)"),
    # --- robotics & AI
    "robotics": ("Robotics", r"(?i:\brobot\w*)"),
    "ros": ("ROS", r"\bROS2?\b"),
    "machine_learning": ("Machine learning / AI", r"(?i:machine[- ]learning|maschinelle\w* lernen|"
                         r"deep learning|neural network|neuronale\w* netz\w*|tensorflow|pytorch|"
                         r"tinyml|edge[- ]ai|embedded[- ]ai|künstliche\w* intelligenz|"
                         r"artificial intelligence)|\bAI\b|\bKI\b"),
    "computer_vision": ("Computer vision", r"(?i:computer vision|bildverarbeitung|opencv|"
                        r"image processing)"),
}

_COMPILED = {key: re.compile(pattern) for key, (_, pattern) in SKILLS.items()}


def display(key: str) -> str:
    return SKILLS[key][0]


def find_skills(text: str) -> dict[str, list[re.Match]]:
    """All skills mentioned in the text, with their match objects."""
    found: dict[str, list[re.Match]] = {}
    for key, rx in _COMPILED.items():
        matches = list(rx.finditer(text or ""))
        if matches:
            found[key] = matches
    return found


def detect_skills(text: str) -> list[str]:
    return sorted(find_skills(text))
