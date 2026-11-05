"""Matching tests with GENERIC sample facts (not the real user's data)."""

import pytest

from careerpilot.matching.disciplines import classify_disciplines, relevance
from careerpilot.matching.profile import build_profile
from careerpilot.matching.requirements import education_fit, split_sections
from careerpilot.matching.scorer import is_relevant, score_job
from careerpilot.profile.facts import import_facts

SAMPLE_FACTS = [
    {"key": "s01", "category": "profile", "content": "Nearly 3 years of experience in automotive testing"},
    {"key": "s02", "category": "profile", "content": "Interests: robotics, machine learning"},
    {"key": "s03", "category": "education",
     "content": "M.Sc. Embedded Systems Design, Example University, 04/2025 – expected 09/2027"},
    {"key": "s03b", "category": "education",
     "content": "Bachelor's in Electrical and Electronics Engineering, Example College"},
    {"key": "s04", "category": "skill", "content": "Programming: Python, C, VHDL, C++ (basic)"},
    {"key": "s05", "category": "project",
     "content": "Own work: VHDL IP on Zynq-7000 FPGA with AXI4-Lite. Team work: Java GUI, Verilog"},
    {"key": "s06", "category": "skill", "content": "Protocols: CAN, UDS"},
    {"key": "s07", "category": "skill", "content": "AUTOSAR (basic), E/E architecture fundamentals"},
    {"key": "s08", "category": "language", "content": "English C1; German B1"},
    {"key": "s09", "category": "availability", "private": True, "content": "TensorFlow secret"},
    {"key": "s10", "category": "skill", "content": "Functional safety: ISO 26262, FMEA"},
    {"key": "s11", "category": "experience",
     "content": "Automated test cases in dSPACE AutomationDesk on HIL rigs"},
    {"key": "s12", "category": "project",
     "content": "Analog signal conditioning circuit, ADC on ATmega32, lab equipment, soldering"},
    {"key": "s13", "category": "skill", "content": "MATLAB/Simulink, Stateflow, model-based"},
]


@pytest.fixture
def profile(conn):
    import_facts(conn, [dict(f, source="user_confirmed") for f in SAMPLE_FACTS])
    return build_profile(conn)


def job(title, description="", job_type="internship", country="DE", location="Munich",
        language="en", deadline=None):
    return {"title": title, "description": description, "job_type": job_type,
            "country": country, "location": location, "language": language,
            "deadline": deadline}


REQ = "\nYour profile:\n"


# ------------------------------------------------------------ profile rules
def test_profile_uses_only_verified_own_skills(profile):
    s = profile.skills
    assert {"python", "c", "vhdl", "soc", "axi", "can", "uds", "iso26262", "fmea",
            "dspace", "hil", "test_automation"} <= set(s)
    assert "java" not in s and "verilog" not in s               # team work excluded
    assert "robotics" not in s and "machine_learning" not in s  # interests / private excluded


def test_basic_skills_get_half_credit(profile):
    assert profile.skills["cpp"].credit == 0.5
    assert profile.skills["autosar"].credit == 0.5
    assert profile.skills["ee_architecture"].credit == 0.5
    assert profile.skills["c"].credit == 1.0


def test_profile_language_experience_graduation_degrees(profile):
    assert (profile.german, profile.english) == ("B1", "C1")
    assert profile.experience_years == 2.75
    assert profile.graduation == "09/2027"
    assert profile.degree_fields == {"electrical", "electronics", "embedded"}


def test_implied_skill_is_marked(profile):
    assert profile.skills["diagnostics"].credit == 0.5
    assert "implied" in profile.skills["diagnostics"].note


# ------------------------------------------------------------ disciplines
def test_discipline_relevance_comes_from_facts(profile):
    rel = relevance(profile)
    assert rel["fpga_digital"][0] == "core"
    assert rel["electronics_hw"][0] == "core"
    assert rel["electrical"][0] == "core"
    assert rel["ai"][0] == "adjacent"         # ML only an interest => not core
    assert rel["energy"][0] == "adjacent"     # supported by the EEE degree only


def test_classify_disciplines():
    assert classify_disciplines("Werkstudent Hardwareentwicklung (m/w/d)") == ["electronics_hw"]
    assert "power_electronics" in classify_disciplines("Praktikum Leistungselektronik")
    assert classify_disciplines("Office Manager") == []


def test_relevance_is_broad_but_not_unrelated(profile):
    assert is_relevant("Praktikum Regelungstechnik", "", profile)          # control systems
    assert is_relevant("Werkstudent Energietechnik", "", profile)          # adjacent via degree
    assert not is_relevant("Werkstudent Marketing", "Social media", profile)
    assert is_relevant("Student job", "Python and VHDL needed", profile)   # 2 verified skills


# ------------------------------------------------------------ requirement parsing
def test_sections_split_mandatory_optional_tasks():
    text = ("Deine Aufgaben:\nDu entwickelst Software in Python.\n"
            "Dein Profil:\nStudium der Elektrotechnik\nKenntnisse in VHDL\n"
            "Erfahrung mit Verilog ist von Vorteil\nWir bieten:\nObstkorb")
    s = split_sections(text)
    assert s.has_sections and "VHDL" in s.required and "Python" in s.other
    assert "Verilog" in s.optional and "Verilog" not in s.required


def test_education_fit():
    own = {"electrical", "electronics", "embedded"}
    assert education_fit("Studium der Elektrotechnik oder Informatik", own)[0] == "fits"
    assert education_fit("Master student in Mechatronics", own)[0] == "partial"
    assert education_fit("Studium der Betriebswirtschaftslehre (BWL)", own)[0] == "no"
    assert education_fit("Studium Maschinenbau oder vergleichbar", own)[0] == "partial"
    assert education_fit("Du bist motiviert.", own)[0] == "not_stated"


# ------------------------------------------------------------ categories
def test_category_a_strong_match(profile):
    r = score_job(job("Werkstudent FPGA Development (m/w/d)",
                      "Tasks: build IP cores." + REQ + "Studies in electrical engineering. "
                      "VHDL, Zynq SoC, AXI, Python.", job_type="werkstudent"), profile)
    assert r.category == "A" and not r.missing_mandatory
    assert "FPGA / SoC / Digital Design" in r.disciplines
    assert sum(p["max"] for p in r.breakdown.values()) == 100


def test_missing_mandatory_skills_cannot_hide_behind_score(profile):
    r = score_job(job("Embedded Linux Intern", REQ + "Yocto, Verilog, Java and Linux required. "
                      "C knowledge."), profile)
    assert r.category == "C"
    assert {"Java", "Verilog/SystemVerilog"} <= set(r.missing_mandatory)
    assert any("Missing important mandatory skills" in x for x in r.category_reasons)


def test_optional_skills_do_not_count_as_missing_mandatory(profile):
    r = score_job(job("Praktikum FPGA", REQ + "VHDL, FPGA, Python, C.\n"
                      "Verilog experience is a plus."), profile)
    assert r.category == "A" and "Verilog/SystemVerilog (optional)" in r.unknown


def test_transferable_adjacent_field_is_good_match(profile):
    r = score_job(job("Praktikum Leistungselektronik (m/w/d)",
                      REQ + "Studium der Elektrotechnik. Messtechnik, MATLAB, analog circuit "
                      "design, Oszilloskop."), profile)
    assert r.category in ("A", "B") and "Power Electronics / Drives" in r.disciplines


def test_degree_mismatch_is_unsuitable(profile):
    r = score_job(job("Praktikum Controlling", REQ + "Studium der BWL. Excel. Python."), profile)
    assert r.category == "D" and any("Degree mismatch" in x for x in r.category_reasons)


def test_fluent_german_caps_at_stretch_and_mandatory_is_unsuitable(profile):
    fluent = score_job(job("Praktikum Embedded", REQ + "VHDL, Python, Zynq, FPGA.\n"
                           "Sehr gute Deutsch- und Englischkenntnisse."), profile)
    assert fluent.category == "C" and fluent.language["status"] == "fluent_german"
    assert fluent.penalties[0]["points"] == -20
    must = score_job(job("Praktikum Embedded", REQ + "VHDL, Python, Zynq, FPGA.\n"
                         "Verhandlungssichere Deutschkenntnisse sind zwingend erforderlich."),
                     profile)
    assert must.category == "D" and must.penalties[0]["points"] == -30


def test_good_german_caps_at_b_and_level_never_assumed(profile):
    r = score_job(job("Praktikum FPGA", REQ + "VHDL, FPGA, Python, C. Gute Deutschkenntnisse."),
                  profile)
    assert r.category == "B" and r.language["yours"] == "B1"


def test_senior_and_experience_blockers(profile):
    senior = score_job(job("Sr Engineer Firmware", REQ + "C", job_type="full_time"), profile)
    assert senior.category == "D" and senior.penalties[0]["points"] == -25
    years = score_job(job("Embedded Software Engineer", REQ + "C, Python, VHDL. At least 8 "
                          "years of experience.", job_type="full_time"), profile)
    assert years.category == "D"


def test_completed_master_required_is_unsuitable_for_now(profile):
    r = score_job(job("Embedded Software Engineer", REQ + "Completed Master's degree in EE. C.",
                      job_type="full_time"), profile)
    assert r.category == "D" and any("09/2027" in x for x in r.category_reasons)


def test_mandatory_internship_and_hours_and_deadline_blockers(profile):
    assert score_job(job("Praktikum FPGA", REQ + "VHDL. Nur Pflichtpraktikum."),
                     profile).category == "D"
    assert score_job(job("Praktikum FPGA", REQ + "VHDL, FPGA, C, Python. Pflicht- oder "
                         "freiwilliges Praktikum."), profile).category == "A"
    assert score_job(job("Werkstudent Test", REQ + "VHDL. 25 Stunden pro Woche.",
                         job_type="werkstudent"), profile).category == "D"
    assert score_job(job("Praktikum FPGA", REQ + "VHDL", deadline="2020-01-01"),
                     profile).category == "D"


def test_full_time_is_future_opportunity_not_penalised(profile):
    r = score_job(job("Junior Embedded Software Engineer", REQ + "VHDL, C, Python, FPGA",
                      job_type="full_time"), profile)
    assert any(f.startswith("FUTURE OPPORTUNITY") for f in r.flags) and not r.penalties


def test_few_recognised_requirements_max_b(profile):
    r = score_job(job("Test Engineer", REQ + "FMEA"), profile)
    assert r.category == "B" and any("check the posting" in f for f in r.flags)


def test_unrelated_job_is_d(profile):
    assert score_job(job("Marketing Intern", REQ + "Social media"), profile).category == "D"


def test_no_description_flagged(profile):
    r = score_job(job("Praktikant Elektrotechnik (m/w/d)"), profile)
    assert any("No description" in f for f in r.flags) and r.category in ("B", "C")


def test_safety_integrity_level_is_not_sil_testing(profile):
    r = score_job(job("Safety Intern", REQ + "Hardware up to SIL 2 according to IEC 61508"),
                  profile)
    assert "SIL testing" not in r.unknown


def test_word_can_is_not_can_bus(profile):
    r = score_job(job("Intern", REQ + "You can work with VHDL"), profile)
    assert [m["skill"] for m in r.matched] == ["VHDL"]


def test_evidence_points_to_fact_keys(profile):
    r = score_job(job("FPGA Intern", REQ + "VHDL"), profile)
    vhdl = next(m for m in r.matched if m["skill"] == "VHDL")
    assert "s04" in vhdl["evidence"]


def test_ai_job_with_missing_core_requirement_is_stretch(profile):
    r = score_job(job("Working Student AI models", REQ + "Machine learning with PyTorch. Python."),
                  profile)
    assert r.category == "C" and "Machine learning / AI" in r.missing_mandatory


def test_non_engineering_roles_are_excluded(profile):
    from careerpilot.matching.scorer import is_engineering_role
    sales = score_job(job("AI Go-to-Market Large Deal Sales", REQ + "Python, AI"), profile)
    assert sales.category == "D"
    assert not is_relevant("AI Go-to-Market Large Deal Sales", "", profile)
    assert is_engineering_role("Vertriebsingenieur Elektrotechnik")      # technical sales kept
    assert is_engineering_role("Werkstudent Hardwareentwicklung")


def test_vocational_and_trainer_roles_are_not_targets(profile):
    for title in ("Ausbildung Elektroniker für Energie- und Gebäudetechnik (m/w/d)",
                  "Ausbilder (m/w/d) Elektronik", "Umschulung Mechatroniker",
                  "Duales Studium Elektrotechnik",
                  "PRAKTIKUM zur beruflichen Orientierung im Bereich Elektrotechnik"):
        assert not is_relevant(title, "Analog circuits, ADC, soldering, lab equipment", profile)
        r = score_job(job(title, REQ + "Elektronik, ADC, soldering"), profile)
        assert r.category == "D", title
    assert is_relevant("Praktikum Elektronikentwicklung", "", profile)


def test_model_predictive_control_is_recognised_and_not_assumed(profile):
    r = score_job(job("Praktikum Prädiktive Regelung",
                      "- Ausbildung: Masterstudium Elektrotechnik oder vergleichbar\n"
                      "- Erfahrungen: Programmierkenntnisse in Python oder Matlab/Simulink; "
                      "Kenntnisse in modellprädiktiver Regelung", language="de"), profile)
    assert "Model predictive control (MPC)" in r.missing_mandatory
    assert r.category in ("B", "C")


def test_english_only_language_line_is_not_penalised(profile):
    r = score_job(job("Praktikum Regelung", "Python, MATLAB, VHDL.\n- Sprachen: "
                      "verhandlungssicheres Englisch", language="de"), profile)
    assert r.breakdown["language"]["points"] == 10 and r.language["status"] == "ok"
    both = score_job(job("Praktikum Regelung", "Python.\n- Sprachen: gute Deutsch- und "
                         "Englischkenntnisse", language="de"), profile)
    assert both.language["status"] == "good_german"


def test_labelled_requirement_lines_bosch_style(profile):
    text = ("Intro text.\n- Während deines Praktikums erweiterst du Regelungsalgorithmen.\n"
            "- Du recherchierst Optimierungsverfahren.\n"
            "- Ausbildung: Masterstudium Elektrotechnik oder vergleichbar\n"
            "- Erfahrungen und Know-how: Python oder Matlab/Simulink; Kenntnisse in "
            "modellprädiktiver Regelung\n- Sprachen: verhandlungssicheres Englisch")
    s = split_sections(text)
    assert s.has_sections and "modellprädiktiver" in s.required
    assert "Regelungsalgorithmen" in s.other and "Regelungsalgorithmen" not in s.required
    r = score_job(job("Praktikum Prädiktive Regelung", text, language="de"), profile)
    assert r.missing_mandatory == ["Model predictive control (MPC)"]
    assert r.category == "B" and r.language["status"] == "ok"


def test_basic_skill_does_not_meet_very_good_requirement(profile):
    text = ("Qualifikationen\n- Studium Informatik oder ingenieurwissenschaftlich\n"
            "- Sichere Deutsch- und Englischkenntnisse in Wort und Schrift\n"
            "- Sehr gute Kenntnisse in C++ und der Vulkan API\n- Idealerweise Python\n"
            "- Versionskontrollsysteme (Git)")
    r = score_job(job("Werkstudent*in Softwareentwicklung", text, job_type="werkstudent",
                      language="de"), profile)
    assert any(m.startswith("C++ (advanced level required") for m in r.missing_mandatory)
    assert "3D graphics APIs (Vulkan / OpenGL / DirectX)" in r.missing_mandatory
    assert r.language["status"] == "good_german"
    assert r.category == "C"
    # a basic skill still counts where only basic/plain knowledge is asked
    plain = score_job(job("Praktikum", REQ + "C++ knowledge, VHDL, Python, FPGA"), profile)
    assert not any("C++" in m for m in plain.missing_mandatory)


def test_currently_studying_counts_as_degree_requirement():
    own = {"electrical", "electronics", "embedded"}
    assert education_fit("You are currently studying electrical engineering, automation "
                         "engineering or a comparable field", own)[0] == "fits"
