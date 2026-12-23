"""Pilihan integrasi ACS: GenieACS atau Native ACS. Hanya satu yang aktif di UI."""
from models import db, SystemConfig

KEY = 'acs_provider'
CHOICES = ('genieacs', 'native')


def current():
    row = SystemConfig.query.filter_by(key=KEY).first()
    if row and row.value in CHOICES:
        return row.value
    # Belum pernah dipilih: ikuti pengaturan yang sudah ada.
    import acs_client
    nbi = SystemConfig.query.filter_by(key='genieacs_nbi_url').first()
    return 'genieacs' if nbi and nbi.value and not acs_client.configured() else 'native'


def save(choice):
    if choice not in CHOICES:
        raise ValueError(choice)
    row = SystemConfig.query.filter_by(key=KEY).first()
    if row:
        row.value = choice
    else:
        db.session.add(SystemConfig(key=KEY, value=choice))
    db.session.commit()
