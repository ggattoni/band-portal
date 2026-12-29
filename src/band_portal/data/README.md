# Common passwords

`common-passwords.txt.gz` holds the passwords of 12 to 128 printable ASCII characters, in lower case, from two lists in [SecLists](https://github.com/danielmiessler/SecLists) (MIT License, Copyright (c) 2018 Daniel Miessler).

- Upstream revision: [`66bc23da38eb2bac96c8e0d8b4c661069cfc2355`](https://github.com/danielmiessler/SecLists/tree/66bc23da38eb2bac96c8e0d8b4c661069cfc2355), of 24 December 2026
- Retrieved: 24 December 2026
- Result: 72,518 passwords

| File | SHA-256 |
|---|---|
| `Passwords/Common-Credentials/xato-net-10-million-passwords-1000000.txt` | `424a3e03a17df0a2bc2b3ca749d81b04e79d59cb7aeec8876a5a3f308d0caf51` |
| `Passwords/Common-Credentials/Pwdb_top-1000000.txt` | `e9a88f67aafe65496682dc374559ee714e978bee50314767494c3e37a18c9fc8` |
| `common-passwords.txt`, uncompressed | `1e0bba13021e028e61a5bdb6d9775d8ee7e0455a30006b651f7cb56d35b35564` |

To rebuild it from those two files:

```bash
cat xato-net-10-million-passwords-1000000.txt Pwdb_top-1000000.txt |
  LC_ALL=C grep -aE '^[ -~]{12,128}$' | tr A-Z a-z | LC_ALL=C sort -u > common-passwords.txt
gzip -9 common-passwords.txt
```

If `MIN_LENGTH` in `passwords.py` goes below 12, rebuild the list with the new minimum. Otherwise shorter common passwords would be accepted.
