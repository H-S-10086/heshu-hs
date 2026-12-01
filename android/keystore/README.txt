HeShu HS signing keys
=====================

This directory intentionally contains no key material.

Repository policy
-----------------
- No keystore, private key, or password file is ever committed.
- The repository history was rewritten on 2026-12-02 to remove the old
  public development keystore and its password.

Local development
-----------------
Generate a local-only development key on first use:

    python android/build_apk.py --new-key

Default locations (outside the repository):

    ~/.heshu/dev.jks
    ~/.heshu/dev.pass

The development build uses package `io.heshu.hs.dev`; it cannot overwrite
or be overwritten by the official package `io.heshu.hs`.

Official release
----------------
The official package `io.heshu.hs` is signed only in CI with the private
release key, injected from the GitHub Actions environment `release`
Secrets `HS_KEYSTORE_B64` / `HS_KS_PASS` / `HS_KS_ALIAS`.

The key is decoded to a temporary directory for signing and deleted
immediately afterwards. It is never uploaded as an artifact, printed,
packed, or committed. The official certificate SHA-256 fingerprint is
published in `SECURITY.md` and in the release asset
`APK-CERT-SHA256.txt`.

Do not use any development key for official distribution.
