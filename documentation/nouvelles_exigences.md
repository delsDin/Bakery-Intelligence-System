Je veux que le backend soit un moteur complet, sur lequel on peut construire le frontend après selon les besoins de l'atelier. On peut donc activer certaines fonctionnalité sans activer d'autres.

Je veux alors ajouter ces exigences :
- Un moteur leger
- Architecture modulaire
- Documentation OpenAPI pour faciliter la maintenance
- Désormais : Définir les besoins métier avant chaque module
- Politique de conservation et sauvegardes contre l'accumulation des données
- Permissions, validation, journalisation et tests contre la sécurité centralisée
- Collecter des données avant d'entraîner les modèles avancés

Chaque module doit posséder :
- Ses propres règles métier.
- Ses modèles de données.
- Ses services.
- Ses endpoints API.
- Ses permissions.
- Ses tests.
- Sa documentation.

Qu'en dis-tu ?