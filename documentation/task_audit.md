Audit en six axes :

Axe				|	Points à vérifier
---|---|
API				|	Schémas de requête/réponse, erreurs, pagination, filtres et cohérence des endpoints
Base de données		|	Relations, contraintes, index, intégrité et cohérence des migrations
Sécurité			|	Permissions réelles, accès croisés, protection des données et rate limiting
Métier				|	Commandes, paiements, annulations, stocks, marges et livraisons
Data Science		|	Qualité des données, précision, biais et performances des prévisions
Exploitation			|	Déploiement, sauvegardes restaurables, logs, monitoring et gestion des erreurs

Il y a également quelques points métier à examiner :
1. Production : le calcul des besoins existe, mais l'inventaire ne décrit pas un véritable planning de fabrication avec affectation des tâches et suivi d'avancement.
2. Paiements : l'enregistrement Mobile Money existe, mais une intégration directe avec les opérateurs n'est pas explicitement décrite.
3. WhatsApp : la réception et le traitement des messages sont prévus, mais il faut vérifier la gestion des conversations, les erreurs de livraison et les cas de reprise.
4. Notifications : les canaux sont déclarés, mais les fournisseurs d'envoi et leur configuration opérationnelle restent à vérifier.
5. Prévisions : il faut mesurer leur fiabilité avant de les présenter comme des recommandations opérationnelles.