# Authentification OAuth2 — guide pour l'app mobile (iOS / Android)

Le service d'auth expose un serveur OAuth2 **Authorization Code + PKCE (S256)**. L'app native
ouvre le login dans le navigateur système, récupère un code, l'échange contre un
`access_token` + `refresh_token`, puis appelle les APIs avec `Authorization: Bearer`.
**Aucun cookie** n'est utilisé côté app.

## 1. Paramètres

| | Staging | Production |
|---|---|---|
| Base URL (API d'auth) | `https://api.auth.staging.chauffagistes-btc.fr` | `https://api.auth.chauffagistes-btc.fr` |
| `client_id` | `chauffagistes-mobile` | `chauffagistes-mobile` |
| `scope` | `app` | `app` |
| Authorize | `GET {base}/oauth/authorize` | idem |
| Token | `POST {base}/oauth/token` | idem |
| Revoke | `POST {base}/oauth/revoke` | idem |
| Métadonnées (RFC 8414) | `GET {base}/.well-known/oauth-authorization-server` | idem |

Client **public** : pas de `client_secret`. La sécurité repose sur PKCE (obligatoire, `S256` uniquement ; `plain` est refusé).

### `redirect_uri` autorisées (correspondance **exacte**)

| Usage | Valeur |
|---|---|
| Développement / simulateur | `fr.chauffagistes.app://oauth/callback` |
| Production (Universal Link / App Link) | `{base}/oauth/app-callback` |

Toute autre valeur est refusée avec un `400` (pas de redirection). Le schéma custom est volontairement
accepté en prod aussi pour le moment ; préférez l'Universal Link dès qu'il est configuré (un schéma custom
peut être revendiqué par une autre app).

## 2. Déroulé

```
App                         Navigateur système              api.auth (back)        auth (front)
 │  génère verifier/challenge/state
 │── ouvre /oauth/authorize?... ──────────────►│
 │                                              │── pas de session ──► 302 login ───────►│ (Discord / mot de passe / Lightning)
 │                                              │◄─────────── retour sur /oauth/authorize/resume?request=… ─┘
 │                                              │── 302 redirect_uri?code=…&state=…
 │◄──── callback intercepté par l'app ──────────│
 │── POST /oauth/token (code + verifier) ───────────────────────────────►│
 │◄── access_token, refresh_token, user ────────────────────────────────│
```

Si l'utilisateur a déjà une session web valide dans le navigateur système, il n'y a **pas d'écran de login** :
le code est renvoyé directement (SSO).

### 2.1 Générer PKCE et `state`

- `code_verifier` : 43 à 128 caractères parmi `A-Z a-z 0-9 - . _ ~` (32 octets aléatoires en base64url sans padding = 43 car.).
- `code_challenge` = `BASE64URL(SHA256(code_verifier))`, **sans padding `=`**.
- `state` : valeur aléatoire propre à la tentative, **à vérifier au retour**.

Vecteur de test (RFC 7636) : verifier `dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk`
→ challenge `E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM`.

### 2.2 `GET /oauth/authorize`

Paramètres (query string, tous encodés) :

| Paramètre | Valeur |
|---|---|
| `response_type` | `code` |
| `client_id` | `chauffagistes-mobile` |
| `redirect_uri` | l'une des valeurs ci-dessus |
| `code_challenge` | challenge S256 |
| `code_challenge_method` | `S256` |
| `state` | aléatoire |
| `scope` | `app` (optionnel, défaut `app`) |

Retour (302 vers `redirect_uri`) :

- succès : `?code=<code>&state=<state>` — le code vit **60 s**, usage **unique**.
- erreur de protocole : `?error=<code>&error_description=…&state=<state>`
  (`invalid_request`, `unsupported_response_type`, `invalid_scope`).
- `client_id` ou `redirect_uri` invalides : **pas de redirection**, page JSON `400` affichée dans le navigateur
  (`invalid_client` / `invalid_request`). L'app ne reçoit rien : l'afficher comme échec de connexion.

### 2.3 `POST /oauth/token` — échange du code

`Content-Type: application/x-www-form-urlencoded` (JSON accepté aussi).

```
grant_type=authorization_code
code=<code reçu>
client_id=chauffagistes-mobile
redirect_uri=<EXACTEMENT la même que pour /authorize>
code_verifier=<verifier d'origine>
device_name=iPhone de Hugo        (optionnel, affiché plus tard dans la liste des appareils)
```

Réponse `200` :

```json
{
  "access_token": "<jwt>",
  "token_type": "Bearer",
  "expires_in": 900,
  "refresh_token": "<opaque>",
  "scope": "app",
  "user": { "user_id": "42", "pseudo": "alice" }
}
```

- `access_token` : JWT, **15 min**. À garder en mémoire.
- `refresh_token` : opaque, **30 jours glissants** (renouvelés à chaque rotation). À stocker dans le **Keychain** (iOS) / **Keystore** (Android), jamais en `UserDefaults`/`SharedPreferences`.
- Les réponses portent `Cache-Control: no-store`.

### 2.4 Refresh (à chaque expiration ou sur `401`)

```
grant_type=refresh_token
client_id=chauffagistes-mobile
refresh_token=<le dernier reçu>
```

La réponse a le même format que ci-dessus et contient un **nouveau** `refresh_token`.

> ⚠️ **Rotation avec détection de rejeu.** Chaque refresh token n'est valable **qu'une fois**. Si un token déjà utilisé
> est présenté (même par erreur), **toute la session de l'appareil est révoquée** et il faut se reconnecter. Donc :
>
> 1. **Enregistrer le nouveau refresh token avant d'utiliser le nouvel access token**, de façon atomique (Keychain `SecItemUpdate`).
> 2. **Un seul refresh à la fois** (single-flight) : si 5 requêtes reçoivent `401` en même temps, une seule appelle `/oauth/token`, les autres attendent son résultat. Sans cela, l'app se déconnecte elle-même.
> 3. Ne jamais rejouer un refresh en cas d'erreur réseau *après* envoi de la requête sans avoir lu la réponse : si le serveur a tourné le token mais que la réponse est perdue, l'ancien token est perdu (pas de période de grâce pour l'instant). Dans ce cas la prochaine tentative échouera avec `invalid_grant` → reconnexion.

### 2.5 Erreurs de `/oauth/token`

Réponse `400` (ou `401` pour `invalid_client`) : `{"error": "...", "error_description": "..."}`.

| `error` | Cause | Action app |
|---|---|---|
| `invalid_grant` | code inconnu / expiré / déjà utilisé, verifier ou `redirect_uri` incorrects, refresh token expiré / révoqué / rejoué | Effacer les tokens, relancer le login |
| `invalid_request` | paramètre manquant | Bug côté app |
| `invalid_client` | mauvais `client_id` | Bug de config |
| `unsupported_grant_type` | grant autre que `authorization_code` / `refresh_token` | Bug côté app |

Une erreur **réseau** ou un `5xx` ne doit **pas** effacer les tokens : réessayer plus tard.

### 2.6 Logout — `POST /oauth/revoke`

```
token=<refresh_token>
client_id=chauffagistes-mobile
```

Répond toujours `200` (même si le token est inconnu). Révoque tous les refresh tokens de cet appareil.
Effacer ensuite le Keychain. Faire le revoke « au mieux » : ne pas bloquer le logout local s'il échoue.

## 3. Appeler les APIs

`Authorization: Bearer <access_token>`.

- **auth-service** (`/me`, `/providers`…) : accepte `Bearer`. `GET /me` → `{"user_id","pseudo"}` ; `401` si absent / expiré / invalide.
- ⚠️ Certains services valident le JWT directement : **`bitcoin-service` lit le header `Authorization` brut, sans préfixe `Bearer `** (cf. `src/middlewares/get_user.py`). Vérifier le format attendu de chaque service avant de l'appeler ; ne pas supposer que `Bearer` est partout accepté.
- Le token mobile est un JWT « complet » (mêmes droits que la session web, `type: "access"`, claim `client_id: "chauffagistes-mobile"`). Ne le décodez pas pour une logique métier : seul le serveur le fait foi.

## 4. iOS (Swift)

Utiliser **`ASWebAuthenticationSession`** (pas de `WKWebView` : interdit par la RFC 8252 et expose les identifiants).
Ne **pas** activer `prefersEphemeralWebBrowserSession` si vous voulez le SSO avec la session web existante.
Pas de dépendance nécessaire (AppAuth-iOS fonctionne aussi si vous le préférez, les endpoints sont découvrables via la métadonnée RFC 8414).

```swift
import AuthenticationServices
import CryptoKit

struct PKCE {
    let verifier: String
    var challenge: String {
        Data(SHA256.hash(data: Data(verifier.utf8))).base64URLEncoded
    }
    static func make() -> PKCE {
        var bytes = [UInt8](repeating: 0, count: 32)
        precondition(SecRandomCopyBytes(kSecRandomDefault, bytes.count, &bytes) == errSecSuccess)
        return PKCE(verifier: Data(bytes).base64URLEncoded)
    }
}

extension Data {
    var base64URLEncoded: String {
        base64EncodedString().replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: "=", with: "")
    }
}

func login(base: URL, anchor: ASPresentationAnchor) async throws -> TokenResponse {
    let pkce = PKCE.make()
    let state = PKCE.make().verifier
    let redirect = "fr.chauffagistes.app://oauth/callback"

    var c = URLComponents(url: base.appendingPathComponent("oauth/authorize"), resolvingAgainstBaseURL: false)!
    c.queryItems = [
        .init(name: "response_type", value: "code"),
        .init(name: "client_id", value: "chauffagistes-mobile"),
        .init(name: "redirect_uri", value: redirect),
        .init(name: "code_challenge", value: pkce.challenge),
        .init(name: "code_challenge_method", value: "S256"),
        .init(name: "scope", value: "app"),
        .init(name: "state", value: state),
    ]

    // Schéma custom (dev). Pour l'Universal Link (iOS 17.4+) :
    //   .https(host: "api.auth.chauffagistes-btc.fr", path: "/oauth/app-callback")
    let callbackURL: URL = try await withCheckedThrowingContinuation { cont in
        let session = ASWebAuthenticationSession(url: c.url!, callbackURLScheme: "fr.chauffagistes.app") { url, error in
            if let url { cont.resume(returning: url) } else { cont.resume(throwing: error!) }
        }
        session.presentationContextProvider = /* objet fournissant `anchor` */
        session.start()
    }

    let items = URLComponents(url: callbackURL, resolvingAgainstBaseURL: false)?.queryItems ?? []
    guard items.first(where: { $0.name == "state" })?.value == state else { throw AuthError.stateMismatch }
    if let err = items.first(where: { $0.name == "error" })?.value { throw AuthError.server(err) }
    guard let code = items.first(where: { $0.name == "code" })?.value else { throw AuthError.missingCode }

    return try await exchange(base: base, code: code, verifier: pkce.verifier, redirect: redirect)
}
```

Points d'attention :

- L'utilisateur qui ferme la feuille → `ASWebAuthenticationSessionError.canceledLogin` : ce n'est pas une erreur à afficher.
- **Universal Link** (prod) : entitlement *Associated Domains* `applinks:api.auth.chauffagistes-btc.fr` (et `…staging…`). Le back sert déjà
  `/.well-known/apple-app-site-association` (composant `/oauth/app-callback`) dès que `APPLE_APP_IDS` est configuré côté serveur —
  sinon il répond `404`. Il faut fournir le **Team ID** et le **bundle id** pour qu'ils soient renseignés. Si Apple a mis un `404` en cache sur son CDN, attendre ou réinstaller l'app.
- Dans le **simulateur**, utilisez le schéma custom (aucun prérequis). Testez avec **Discord** ou **identifiant/mot de passe** ;
  **Lightning nécessite un vrai iPhone** avec un wallet (pas de wallet dans le simulateur).

## 5. Android (Kotlin) — à venir

Même flux : **AppAuth-Android** (ou Custom Tabs) avec les mêmes paramètres, `redirect_uri` = App Link
`{base}/oauth/app-callback` (fichier `assetlinks.json` **pas encore servi** par le back, à ajouter) ou schéma custom en dev.
Stockage du refresh token : Android Keystore / EncryptedSharedPreferences.

## 6. Tester sans l'app (curl)

```bash
BASE=https://api.auth.staging.chauffagistes-btc.fr
VERIFIER=dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk
CHALLENGE=E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM

# 1. Ouvrir dans un navigateur connecté :
echo "$BASE/oauth/authorize?response_type=code&client_id=chauffagistes-mobile&redirect_uri=fr.chauffagistes.app%3A%2F%2Foauth%2Fcallback&code_challenge=$CHALLENGE&code_challenge_method=S256&state=test"
#    Le navigateur échouera à ouvrir le schéma custom : copier le `code=` de l'URL de la barre d'adresse / de la console réseau.

# 2. Échanger (dans les 60 s) :
curl -s $BASE/oauth/token \
  -d grant_type=authorization_code -d code=CODE \
  -d client_id=chauffagistes-mobile \
  -d redirect_uri=fr.chauffagistes.app://oauth/callback \
  -d code_verifier=$VERIFIER

# 3. Vérifier le token :
curl -s $BASE/me -H "Authorization: Bearer ACCESS_TOKEN"
```

## 7. Limites connues / à venir

- Pas d'écran de consentement : tout client enregistré obtient un code si l'utilisateur a une session.
- Pas de période de grâce sur la rotation du refresh token (voir 2.4).
- Pas encore d'endpoint pour lister / révoquer ses appareils (les données `device_name` / `family_id` sont déjà stockées).
- `assetlinks.json` (Android) non servi.
- Le serveur d'auth ne propose pas de `logout` global des autres appareils.

Source de vérité : `src/v1/handlers/oauth.py` et `tests/integration/v1/oauth/test_oauth_http.py` (chaque comportement ci-dessus y est testé).
