# Safe Billet : billetterie de concerts

Site complet : vitrine des concerts, achat de billets, paiement par Orange Money, billets avec code QR unique, contrôle à l'entrée au téléphone, espace organisateur (concerts, prix, places, commandes). Public en français et en anglais.

## Ce que fait le site

**Pour le public**
- Voir les concerts, choisir une catégorie (Standard, VIP...) et un nombre de billets, voir le total.
- Payer par Orange Money : le site affiche le numéro `+224629400769` et le montant exact. Le client envoie l'argent, puis écrit la référence reçue par SMS.
- Retrouver ses billets (avec code QR) sur la page de sa commande dès que tu as confirmé le paiement.

**Pour toi (espace organisateur, `/admin`)**
- Créer et modifier tes concerts : nom, date, lieu, affiche, description, devise (GNF, EUR, USD), catégories de billets avec prix et nombre de places.
- Publier, fermer la vente, remettre en brouillon.
- Vérifier les paiements et **confirmer** les commandes : les billets sont alors créés et envoyés.
- Envoyer les billets par e-mail (si configuré) ou par **WhatsApp** (bouton qui ouvre WhatsApp avec le message prêt).
- Vente sur place (espèces ou Orange Money en main propre) : billets créés tout de suite.
- Contrôle d'entrée : scan du QR avec la caméra du téléphone, ou saisie du code. Un billet ne passe qu'une fois.
- Exporter la liste des billets en CSV (ouvre dans Excel).

## Comment un paiement se passe (important)

Le paiement Orange Money est **vérifié par toi, à la main**. Sans compte marchand Orange Money, aucun site ne peut voir l'argent arriver tout seul.

1. Le client commande, envoie l'argent à ton numéro, puis écrit la référence du SMS sur sa page de commande.
2. Dans `/admin`, tu ouvres **Commandes** du concert. Tu vérifies dans ton application Orange Money que le montant est arrivé avec cette référence.
3. Tu cliques **Confirmer le paiement**. Les billets sont créés. Tu cliques **Envoyer par WhatsApp** (ou l'e-mail part tout seul si tu l'as configuré).

Les places sont réservées 12 heures après la commande. Passé ce délai, elles sont remises en vente. Si le client paie en retard, tu peux encore confirmer sa commande s'il reste des places.

**Carte Visa** : elle n'est **pas active**. Il faut un prestataire de paiement avec un compte vendeur à ton nom (à comparer : conditions, frais, pays acceptés). Le site est prêt à l'accueillir (voir `safebillet/payments.py`), mais ce branchement reste à faire une fois le compte ouvert. En attendant, l'option apparaît « Bientôt disponible » et ne peut pas être choisie.

## Essayer chez toi (facultatif)

Il faut Python 3.10 ou plus.

```
pip install -r requirements.txt
python manage.py set-password     # choisis ton mot de passe organisateur
python manage.py demo             # crée un concert de démonstration
python manage.py run              # ouvre http://localhost:5000
```

Espace organisateur : http://localhost:5000/admin

## Mise en ligne (la partie qui te reste)

### 1. Choisir l'hébergement

Le site garde ses données (concerts, commandes, billets, affiches) dans un dossier. **Il faut un hébergement avec un disque permanent.** Sur un hébergement gratuit dont le disque s'efface à chaque redémarrage, tu perdrais tous les billets vendus.

Deux voies courantes :
- **Un petit serveur (VPS)** : tu installes Python, tu lances le site avec `gunicorn`, et tu mets un domaine devant avec HTTPS.
- **Une plateforme qui lance des applications Python ou Docker** et propose un **volume / disque persistant** : tu y envoies le dossier, tu règles les variables ci-dessous, et tu montes le disque sur `/data`.

Vérifie chez l'hébergeur : disque persistant, HTTPS inclus, prix actuel. Le projet contient un `Procfile` et un `Dockerfile` (non testés ici, voir plus bas).

### 2. Régler les variables d'environnement

Copie le contenu de `.env.example` dans les réglages de l'hébergeur et remplis-le :

| Variable | À mettre |
|---|---|
| `BASE_URL` | l'adresse du site, avec `https://`, sans `/` à la fin |
| `ADMIN_PASSWORD` | un mot de passe long (10 caractères au moins) |
| `ORANGE_MONEY_NUMBER` | `+224629400769` (déjà la valeur par défaut) |
| `INSTANCE_PATH` | le dossier du disque permanent (ex. `/data`) |
| `TRUSTED_PROXIES` | `1` chez la plupart des hébergeurs |
| `SMTP_*` | facultatif : envoi des billets par e-mail |

Le mot de passe peut ensuite être changé dans **Réglages**, et le numéro Orange Money aussi.

### 3. Lancer et vérifier

Commande de démarrage : `gunicorn wsgi:app --workers 2 --threads 4`

Puis, sur l'hébergeur : `python manage.py check` affiche ce qui reste à régler. Ouvre `/admin`, connecte-toi, crée un petit concert de test, **fais un achat de test avec un ami**, confirme-le, et scanne le billet. Fais-le avant ton premier vrai concert, en particulier le scan à la caméra sur le téléphone que tu utiliseras à l'entrée.

### 4. Sauvegardes

Tout est dans le dossier `INSTANCE_PATH` (fichier `safebillet.db` et dossier `uploads`). Copie-le régulièrement ailleurs, et surtout **la veille d'un concert**.

## Ce qui a été testé, et ce qui ne l'a pas été

Testé (28 tests automatiques + essai dans un vrai navigateur, sur ordinateur et téléphone) :
- création de concert, prix, catégories, publication, affiche ;
- achat, réservation des places, **aucune vente en trop**, même avec des achats simultanés ;
- confirmation des paiements, création des billets une seule fois ;
- QR : l'image générée est relue et décodée correctement ; un billet ne passe **qu'une fois**, même si on le scanne douze fois en même temps ;
- sécurité : accès à l'admin protégé par mot de passe (avec blocage après 5 essais), protection contre les formulaires piégés (CSRF), protection des affichages, formules neutralisées dans l'export CSV.

**Non testé, à vérifier chez toi :**
- **Le scan à la caméra sur un vrai téléphone.** Il marche avec la saisie manuelle du code. Sur Chrome Android le lecteur est intégré au navigateur. Sur iPhone, le site charge un petit lecteur depuis internet (`cdnjs.cloudflare.com`) ; je n'ai pas pu le tester sans internet. La caméra exige une adresse `https`.
- **L'envoi d'e-mails** : écrit, mais jamais essayé avec un vrai serveur d'e-mail. Le bouton WhatsApp, lui, fonctionne sans configuration.
- **Le `Dockerfile` et le `Procfile`** : écrits, jamais lancés ici.
- **La carte Visa** : pas branchée (voir plus haut).

## Avant d'ouvrir au public

Je ne suis pas juriste. Vérifie de ton côté ce qui s'applique à toi pour vendre des billets en ligne : déclaration de l'activité, conditions de vente et politique de remboursement (le site n'en affiche pas encore), règles sur les données personnelles (nom, téléphone, e-mail des clients) en Guinée et dans les pays de tes clients. Décide aussi à l'avance ta règle si un concert est annulé.

## Pour les développeurs

- `safebillet/` : application Flask (`routes_public.py`, `routes_admin.py`, `services.py` = règles métier, `qr.py` = générateur de QR sans dépendance, `payments.py` = point d'entrée du prestataire carte).
- Base SQLite. Chaque réservation et chaque scan passent par une transaction exclusive.
- `python -m unittest discover -s tests -t .` lance les tests.
- Politique de sécurité du navigateur stricte : pas de script ni de style écrits dans les pages, tout est dans `static/`.
