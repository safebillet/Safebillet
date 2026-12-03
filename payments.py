"""Modes de paiement.

* Orange Money (manuel) : le client envoie l'argent au numéro de l'organisateur, puis
  indique la référence reçue par SMS. L'organisateur vérifie dans son application
  Orange Money et confirme la commande dans l'admin. Aucun accès automatique au
  compte n'est possible sans compte marchand.

* Carte Visa : nécessite un prestataire de paiement (compte vendeur). Tant qu'aucun
  prestataire n'est branché, `VISA_ENABLED` reste à false et l'option est affichée
  comme « bientôt disponible ». Pour brancher un prestataire, remplacer
  `NullProvider` par une classe qui :
    1. crée une session de paiement (`start_checkout`) et renvoie l'adresse de paiement ;
    2. reçoit la confirmation du prestataire (`handle_webhook`), vérifie sa signature,
       puis appelle `services.confirm_order` pour émettre les billets.
"""

from __future__ import annotations


class PaymentNotConfigured(Exception):
    pass


class NullProvider:
    name = "none"

    def start_checkout(self, order, event, return_url: str) -> str:
        raise PaymentNotConfigured("Aucun prestataire de paiement par carte n'est configuré.")

    def handle_webhook(self, request):
        raise PaymentNotConfigured("Aucun prestataire de paiement par carte n'est configuré.")


def get_provider(_config) -> NullProvider:
    return NullProvider()


def visa_available(config) -> bool:
    return bool(config.get("VISA_ENABLED")) and get_provider(config).name != "none"
