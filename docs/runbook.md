# Runbook d'exploitation

Ce document décrit comment faire tourner le serveur LiveKit en développement et comment l'exposer en HTTPS. La pile complète (`api`, `agent`, `livekit`) est décrite dans [docker.md](docker.md) : `make env && make up`. Les sections suivantes (sauvegardes, etc.) seront ajoutées avec les tickets concernés.

## LiveKit en développement

```
make env            # crée .env depuis .env.example (ne l'écrase jamais)
make livekit-dev    # démarre uniquement le service livekit (docker compose)
curl http://localhost:7880/   # répond "OK" quand le serveur est prêt
```

- Fichiers : `deploy/docker-compose.yml` (services `livekit`, `agent`, `api` ; `make livekit-dev` ne démarre que `livekit`) et `deploy/livekit.yaml` (webhooks vers `http://api:8000/webhooks/livekit`).
- La clé et le secret de l'API ne sont pas dans le fichier de configuration : le compose les transmet au serveur via `LIVEKIT_KEYS`, construit depuis `LIVEKIT_API_KEY` et `LIVEKIT_API_SECRET` de `.env`. Changez les valeurs par défaut avant toute exposition publique.
- `LIVEKIT_NODE_IP` (optionnel, `127.0.0.1` par défaut) est l'adresse annoncée aux navigateurs pour le média WebRTC. Mettez l'IP LAN ou publique de la machine si le navigateur n'est pas sur la même machine.
- `deploy/livekit.yaml` désactive la création automatique de rooms (`room.auto_create: false`) : l'API crée chaque room avant le dispatch de l'agent. Pour un essai manuel avec `scripts/dev_token.py`, ajouter `--create-room` (voir [livekit-integration.md](livekit-integration.md)).
- Arrêt : `docker compose -f deploy/docker-compose.yml --env-file .env down`.

## Pourquoi le HTTPS public est obligatoire

Les navigateurs n'autorisent l'accès au microphone (`getUserMedia`) que dans un contexte sécurisé : une page servie en HTTPS, ou `localhost`. La page `/join` ouverte depuis Slack, sur un autre poste ou sur mobile doit donc être en HTTPS, et le navigateur exige que la connexion de signalisation LiveKit soit en `wss://` (une page HTTPS ne peut pas ouvrir un WebSocket `ws://` non chiffré). LiveKit précise aussi que le certificat doit être émis par une autorité reconnue : un certificat auto-signé ne fonctionne pas.

Seul `http://localhost` fait exception, ce qui suffit pour un test sur la même machine.

## Deux façons d'obtenir du HTTPS

### 1. Un tunnel (spike, développement)

Un tunnel (`cloudflared tunnel`, ngrok ou équivalent) donne une URL `https://...` publique qui redirige vers un port local. Il en faut un pour la page `/join` (port de l'API) et un pour la signalisation LiveKit (port 7880), puis :

```
PUBLIC_BASE_URL=https://<tunnel-api>
LIVEKIT_PUBLIC_URL=wss://<tunnel-livekit>
```

Limite importante : un tunnel HTTP ne transporte que la signalisation (HTTP et WebSocket). Le média WebRTC (UDP 7882, TCP 7881) ne passe pas par lui : le navigateur doit pouvoir joindre directement l'adresse `LIVEKIT_NODE_IP` sur ces ports. Pour un test depuis un autre réseau, il faut donc un hôte avec IP publique et ces ports ouverts, ou un TURN joignable (voir plus bas). Cette contrainte est à vérifier pendant le spike. Si `127.0.0.1` ne fonctionne pas dans Docker (le transfert UDP du port 7882 n'est pas testé ici), utilisez l'IP LAN de la machine dans `LIVEKIT_NODE_IP`.

### 2. Un serveur derrière Traefik (déploiement)

Sur un serveur avec un nom de domaine, un reverse proxy Traefik termine le TLS (certificats Let's Encrypt) et redirige vers `api` (page `/join`, API) et vers `livekit` (signalisation, `wss://livekit.<domaine>`). Un exemple de configuration, `deploy/traefik.example.yml`, est prévu au ticket T-071 ; il n'existe pas encore. Le minimum (en-têtes transmis, `TRUSTED_PROXY_IPS`, limitation de débit, `wss://`) est dans [docker.md](docker.md).

## Ports requis

Valeurs de la documentation LiveKit (service livekit seul, configuration `deploy/livekit.yaml`) :

| Port | Protocole | Rôle | À exposer |
| --- | --- | --- | --- |
| 7880 | TCP (HTTP/WebSocket) | signalisation, API | non en direct : derrière le proxy TLS ou le tunnel ; publié uniquement sur `127.0.0.1` |
| 7881 | TCP | média WebRTC en repli TCP (VPN, pare-feu d'entreprise) | oui |
| 7882 | UDP | média WebRTC, port unique (`rtc.udp_port`) | oui |
| 50000-60000 | UDP | plage média par défaut ; inutilisée tant que `udp_port` est défini | non |
| 5349 ou 443 | TLS | TURN/TLS (optionnel) | oui, si TURN activé |
| 3478 | UDP | TURN/UDP et STUN (optionnel) | oui, si activé |

Le port UDP unique est un choix de ce dépôt pour simplifier Docker et le pare-feu ; la plage 50000-60000 est la valeur par défaut recommandée par LiveKit en production. Attention : les ports publiés par Docker contournent `ufw` (voir https://docs.docker.com/engine/network/packet-filtering-firewalls/). C'est pourquoi le port 7880, dont le secret de développement est public dans le dépôt, n'est publié que sur `127.0.0.1`. Dans les environnements cloud, ouvrez ces ports dans le groupe de sécurité ou le pare-feu du fournisseur. LiveKit recommande le réseau `host` de Docker pour les performances en production ; le compose de développement publie les ports à la place, pour rester utilisable sous macOS et Windows.

## TURN sur TLS (port 443) pour les réseaux mobiles

Certains réseaux mobiles et d'entreprise bloquent l'UDP et les ports inhabituels. Le TURN/TLS de LiveKit, qui fait passer le média dans une connexion TLS, est le mode qui traverse le plus de pare-feu. D'après la documentation :

- il a besoin de son propre nom de domaine et de son propre certificat TLS (distincts de ceux du signal) ;
- sans répartiteur de charge devant, `turn.tls_port` doit valoir 443, car c'est le port annoncé aux clients ; avec un répartiteur de niveau 4, 5349 convient ;
- le TURN/UDP peut aussi être activé sur 443 (déconseillé par LiveKit si un serveur HTTP/3 ou QUIC, comme Traefik avec HTTP/3, occupe déjà l'UDP 443) (`turn.udp_port: 443`) pour les pare-feu qui laissent passer l'UDP 443.

Le bloc `turn:` de `deploy/livekit.yaml` est fourni en commentaire. Il n'est pas activé en développement. Sur un serveur où Traefik occupe déjà le 443, le TURN doit utiliser une autre IP, ou un répartiteur L4 doit aiguiller le 443 : à décider lors du ticket de déploiement.

## `LIVEKIT_URL` et `LIVEKIT_PUBLIC_URL`

| Variable | Utilisée par | Exemple | Pourquoi |
| --- | --- | --- | --- |
| `LIVEKIT_URL` | `api` et `agent` (côté serveur) | `ws://livekit:7880` | adresse interne sur le réseau Docker ; pas de TLS nécessaire, le trafic ne sort pas de l'hôte |
| `LIVEKIT_PUBLIC_URL` | navigateur (page `/join`) | `wss://livekit.example.com` | adresse publique que le navigateur doit pouvoir joindre, en `wss://` à cause du contexte sécurisé |

En développement local sur la même machine, `LIVEKIT_PUBLIC_URL=ws://localhost:7880` suffit (exception `localhost`).

## Sources consultées

- https://docs.livekit.io/home/self-hosting/ports-firewall/ (ports et pare-feu)
- https://docs.livekit.io/home/self-hosting/deployment/ (domaine, TLS, TURN, configuration de production)
- https://docs.livekit.io/home/self-hosting/local/ (mode dev, clés par défaut, liaison réseau)
- https://github.com/livekit/livekit/blob/master/config-sample.yaml (référence des clés de configuration)
- https://github.com/livekit/livekit/blob/master/cmd/server/main.go (option `--keys`, variable `LIVEKIT_KEYS`, `NODE_IP`)
- https://github.com/livekit/livekit/blob/master/Dockerfile (image Alpine, entrypoint)
- https://hub.docker.com/r/livekit/livekit-server/tags (version `v1.13.11` vérifiée via l'API Docker Hub)
