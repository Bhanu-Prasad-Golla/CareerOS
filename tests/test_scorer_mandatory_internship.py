from careerpilot.matching.scorer import _mandatory_only


def test_mandatory_internship_documents_if_applicable_is_not_mandatory_only():
    assert not _mandatory_only("Please attach: excerpt of the study regulations for the "
                               "mandatory internship (if applicable), transcript")
    assert not _mandatory_only("ggf. Nachweis über ein Pflichtpraktikum")
    assert _mandatory_only("Wir bieten ausschließlich ein Pflichtpraktikum an.")
