"""Recognising a consultancy without picking up the software vendors that look
like one.

Measured on 2026-09-18 on the week's 954 permanent jobs: 382 discarded by name,
103 by staffing phrasings, 469 kept. The top of the kept basket no longer
contained any consultancy.
"""

from src.esn import is_esn, name_is_esn, text_is_esn

NAMES = ["capgemini", "cgi", "alten", "groupe sii", "onepoint", "exalt",
        "michael page", "free-work", "groupe talents handicap"]


def test_the_big_names_are_recognised():
    assert name_is_esn("CGI", NAMES)
    assert name_is_esn("ALTEN", NAMES)
    assert name_is_esn("Onepoint", NAMES)


def test_a_subsidiary_is_recognised_through_its_noise_words():
    """"CGI France" and "Groupe SII" carry the same employer."""
    assert name_is_esn("CGI France", NAMES)
    assert name_is_esn("Capgemini Engineering SAS", NAMES)


def test_a_recruiter_is_not_the_employer_either():
    assert name_is_esn("Michael Page", NAMES)


def test_an_aggregator_publishing_as_the_employer_is_caught():
    assert name_is_esn("Free-Work", NAMES)
    assert name_is_esn("Groupe Talents Handicap", NAMES)


def test_a_product_company_is_not_an_esn():
    assert not name_is_esn("Decathlon", NAMES)
    assert not name_is_esn("Doctolib", NAMES)
    assert not name_is_esn("Deezer", NAMES)


def test_the_word_services_alone_never_condemns():
    """"services" would pick up Amazon Web Services and Orange Business
    Services, which are not consultancies. No marker carries this word alone."""
    assert not name_is_esn("Amazon Web Services", NAMES)
    assert not text_is_esn("We are Amazon Web Services, a cloud services provider.")


def test_the_wording_of_a_staffing_arrangement_is_caught():
    assert text_is_esn("Vous interviendrez chez nos clients grands comptes.")
    assert text_is_esn("Pour le compte de nos clients du secteur bancaire.")
    assert text_is_esn("Notre client, un acteur majeur de la distribution.")
    assert text_is_esn("Mission en régie sur Paris.")
    assert text_is_esn("Nous sommes un cabinet de conseil spécialisé data.")
    assert text_is_esn("Rejoignez une ESN à taille humaine.")


def test_an_ordinary_product_posting_is_not_caught():
    assert not text_is_esn(
        "Vous rejoindrez l'équipe data pour construire notre entrepôt "
        "BigQuery et nos pipelines dbt. Stack Python, Airflow, Terraform."
    )


def test_is_esn_accepts_either_signal():
    assert is_esn("CGI", "", NAMES)
    assert is_esn("Une Boîte Inconnue", "Pour l'un de nos clients.", NAMES)
    assert not is_esn("Decathlon", "Rejoignez notre équipe data.", NAMES)
