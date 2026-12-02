# Module `core_auth` : Authentification, Personnel, Audit et Paramètres

## 1. Besoin métier et périmètre
* **Type** : Obligatoire (`required=True`).
* **Objectif** : Fournir le socle de sécurité, de gestion des comptes personnel, d'audit réglementaire, de configuration de l'atelier et de découverte dynamique des modules actifs pour le frontend.
* **Dépendances** : Aucune.

## 2. Règles métier
* Hachage bcrypt des mots de passe, jetons JWT typés (`access`, `refresh`, `password_reset`) liés à `token_version` (invalidation instantanée lors d'un changement de mot de passe ou `logout-all`).
* Limitation de débit par IP réelle (`X-Forwarded-For`) sur les connexions et demandes de réinitialisation.
* Protection anti auto verrouillage empêchant un administrateur de désactiver son propre compte ou de retirer son propre rôle `admin`.
* Journalisation dans `audit_logs` et exécution de la politique de conservation (`retention/run`).

## 3. Modèles, endpoints et permissions
* **Modèles** : `Role`, `User`, `user_roles`, `AuditLog`, `ShopSettings`.
* **Endpoints** : `/api/auth/*`, `/api/users/*`, `/api/audit-logs/*`, `/api/settings/*`, `/api/modules`, `/api/modules/manifest`.
* **Permissions** : `core_auth:users:manage`, `core_auth:audit:read`, `core_auth:retention:run`, `core_auth:settings:manage`, `core_auth:modules:read`.
* **Tests associés** : `tests/test_auth_extended.py`, `tests/test_security_hardening.py`, `tests/test_production_hardening.py`, `tests/test_modular_engine.py`.
