import os, django, json
os.environ.setdefault('DJANGO_SETTINGS_MODULE','config.settings')
django.setup()
from django.test import RequestFactory
from rest_framework.test import force_authenticate, APIRequestFactory
from apps.fournisseurs.models import Fournisseur
from apps.commerce.views import VenteViewSet

f=Fournisseur.objects.first()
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
resp=view(req)
print(resp.status_code)
print(json.dumps(resp.data, ensure_ascii=False, default=str)[:2000])
