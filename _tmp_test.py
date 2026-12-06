import os, django, json
os.environ.setdefault('DJANGO_SETTINGS_MODULE','config.settings')
django.setup()
from rest_framework.test import APIClient
from apps.fournisseurs.models import Fournisseur
f=Fournisseur.objects.first()
print('fournisseur', f and f.pk)
c=APIClient(); c.force_authenticate(user=f.utilisateur)
r=c.post('/api/commerce/ventes/', {
    'client': None,
    'client_occasionnel': {'nom':'Test','prenom':'Client','telephone':'70000000','adresse':''},
    'montant_paye':'0',
    'mode_paiement':'CREDIT',
    'lignes':[{'type_ligne':'LIBRE','nom_produit':'Ciment test','description':'','quantite':'2','prix_unitaire':'5000','remise':'0'}]
}, format='json')
print(r.status_code)
try:
    print(json.dumps(r.data, ensure_ascii=False)[:1500])
except Exception as e:
    print(str(e)[:500])
