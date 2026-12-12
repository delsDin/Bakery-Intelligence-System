# Guide de lancement manuel du serveur et pilotage de l'assistant WhatsApp

Ce guide explique comment démarrer le serveur backend manuellement, l'exposer en HTTPS pour les tests WhatsApp, et activer ou désactiver les deux moteurs d'assistant (API LLM et assistant métier intégré).

## 1. Lancer et arrêter le serveur backend manuellement

### Mode test local rapide (SQLite)
Depuis un terminal :
```bash
cd "/home/dels/Bureau/Bakery Intelligence System/backend"
DATABASE_URL="sqlite:///./local_whatsapp_test.db" WHATSAPP_ENABLED=true .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```
* L'option `--reload` redémarre automatiquement le serveur si vous modifiez un fichier Python.
* Après toute modification de `backend/.env`, arrêtez le serveur (`Ctrl + C`) puis relancez la commande pour recharger les variables d'environnement.

### Mode développement normal (PostgreSQL)
Une fois PostgreSQL démarré et `DATABASE_URL` configuré dans `backend/.env` :
```bash
cd "/home/dels/Bureau/Bakery Intelligence System/backend"
.venv/bin/alembic upgrade head
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

### Arrêter un serveur qui bloque le port 8000
```bash
pkill -f "uvicorn app.main:app"
```

## 2. Exposer le serveur local en HTTPS pour Meta (WhatsApp)

Meta exige une URL publique en HTTPS pour le webhook `/api/webhooks/whatsapp`.

### Option rapide sans compte (`localhost.run`)
Dans un second terminal :
```bash
ssh -o StrictHostKeyChecking=no -o ServerAliveInterval=30 -R 80:127.0.0.1:8000 nokey@localhost.run
```
* Copiez l'URL affichée (`https://<sous-domaine>.app.lhr.life`) et renseignez dans Meta Developers :
  `https://<sous-domaine>.app.lhr.life/api/webhooks/whatsapp`
* En version gratuite, `localhost.run` renouvelle périodiquement l'URL ; si Meta ne reçoit plus les messages, vérifiez l'URL active dans ce terminal.

### Option production (serveur dédié)
En production, le reverse proxy Caddy (`deployment/reverse-proxy/Caddyfile`) gère automatiquement le certificat HTTPS permanent sur votre domaine.

## 3. Activer ou désactiver l'assistant métier et les APIs LLM

Les deux moteurs sont pilotables à chaud (sans redémarrer le serveur) de trois façons.

### Méthode A : Directement depuis WhatsApp (compte `admin`)
Depuis un numéro enregistré sur un compte `admin` (`User.phone`) :
* `/atelier statut assistant` : affiche le mode actif, le fournisseur LLM principal et les compteurs de bascule.
* `/atelier activer ia` : active le moteur LLM externe.
* `/atelier désactiver ia` : désactive le moteur LLM externe.
* `/atelier activer assistant métier` : active l'assistant métier intégré (repli automatique si l'IA échoue).
* `/atelier désactiver assistant métier` : désactive l'assistant métier intégré.
* `/atelier utiliser llm gemini` (ou `openai`, `anthropic`, `custom`) : bascule manuellement le fournisseur LLM principal.

### Méthode B : Via l'API REST (back-office ou `curl`)
1. Récupérer un jeton administrateur :
```bash
TOKEN=$(curl -sS -X POST "http://127.0.0.1:8000/api/auth/staff/login" \
  -H "Content-Type: application/json" \
  -d '{"email":"admin@bakery.com","password":"ChangeMe123!"}' \
  | python3 -c "import sys, json; print(json.load(sys.stdin)['access_token'])")
```
2. Modifier les moteurs (`PATCH /api/settings`) :
```bash
# Exemple : mode LLM seul avec fournisseur custom (Ollama / Groq / Mistral)
curl -sS -X PATCH "http://127.0.0.1:8000/api/settings" \
  -H "Authorization: Bearer ${TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "whatsapp_llm_enabled": true,
    "whatsapp_rule_assistant_enabled": false,
    "whatsapp_llm_primary_provider": "custom",
    "whatsapp_llm_fallback_order": "custom,gemini,openai,anthropic",
    "whatsapp_llm_timeout_seconds": 15
  }'
```
3. Consulter l'état des moteurs et coupe-circuits (`GET /api/assistant/engine-status`) :
```bash
curl -sS "http://127.0.0.1:8000/api/assistant/engine-status" \
  -H "Authorization: Bearer ${TOKEN}"
```
4. Réinitialiser les coupe-circuits après une panne fournisseur (`POST /api/assistant/engine-reset-circuits`) :
```bash
curl -sS -X POST "http://127.0.0.1:8000/api/assistant/engine-reset-circuits" \
  -H "Authorization: Bearer ${TOKEN}"
```

### Méthode C : En ligne de commande locale sur `local_whatsapp_test.db`
```bash
cd "/home/dels/Bureau/Bakery Intelligence System/backend"
DATABASE_URL="sqlite:///./local_whatsapp_test.db" .venv/bin/python -c '
from app.core.database import SessionLocal
from app.models import ShopSettings
with SessionLocal() as db:
    cfg = db.get(ShopSettings, 1)
    cfg.whatsapp_llm_enabled = True
    cfg.whatsapp_rule_assistant_enabled = False
    cfg.whatsapp_llm_primary_provider = "custom"
    db.commit()
    print("OK:", cfg.whatsapp_llm_enabled, cfg.whatsapp_rule_assistant_enabled, cfg.whatsapp_llm_primary_provider)
'
```

## 4. Rappel de configuration des fournisseurs LLM dans `backend/.env`

* **Gemini** : `GEMINI_API_KEY`, `GEMINI_MODEL="gemini-2.5-flash"` (sans `:generateContent`), `GEMINI_API_BASE_URL="https://generativelanguage.googleapis.com/v1beta"`.
* **OpenAI** : `OPENAI_API_KEY`, `OPENAI_MODEL="gpt-4o-mini"`, `OPENAI_API_BASE_URL="https://api.openai.com/v1"`.
* **Anthropic** : `ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL="claude-3-5-haiku-latest"`, `ANTHROPIC_API_BASE_URL="https://api.anthropic.com/v1"`.
* **Personnalisé compatible OpenAI (Ollama, Groq, Mistral, OpenRouter)** : `CUSTOM_LLM_API_KEY`, `CUSTOM_LLM_MODEL`, et `CUSTOM_LLM_API_BASE_URL` se terminant par **`/v1`** (ex. `https://ollama.com/v1` ou `http://127.0.0.1:11434/v1`).

