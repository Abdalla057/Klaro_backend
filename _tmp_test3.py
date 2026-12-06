import os, django, json
os.environ.setdefault('DJANGO_SETTINGS_MODULE','config.settings')
django.setup()
from rest_framework.test import APIRequestFactory, force_authenticate
from apps.fournisseurs.models import Fournisseur
from apps.commerce.views import VenteViewSet
from apps.abonnements.models import AbonnementFournisseur
f=Fournisseur.objects.first()
# ensure active abonnement
ab = getattr(f, 'abonnement', None)
if ab:
    print('abonnement statut:', ab.statut, 'est_actif:', ab.est_actif)
else:
    print('no abonnement')
# patch est_actif by forcing
from unittest.mock import patch, PropertyMock
factory=APIRequestFactory()
payload={
    'client': None,
    'client_occasionnel': {'nom':'Test','prenom':'Client','telephone':'70000000','adresse':''},
    'montant_paye':'0',
    'mode_paiement':'CREDIT',
    'lignes':[{'type_ligne':'LIBRE','nom_produit':'Ciment test','description':'','quantite':'2','prix_unitaire':'5000','remise':'0'}]
}
req=factory.post('/api/commerce/ventes/', payload, format='json')
force_authenticate(req, user=f.utilisateur)
view=VenteViewSet.as_view({'post':'create'})
with patch('apps.abonnements.permissions.AbonnementActifPermission.has_permission', return_value=True):
    resp=view(req)
print(resp.status_code)
try:
    print(json.dumps(resp.data, ensure_ascii=False, default=str)[:2000])
except Exception:
    print(resp)
