"""The camera page's settings from a terminal on the Mac (the companion site sees a change within two seconds):

  python -m dispatch.notes_viewer.ar status
  python -m dispatch.notes_viewer.ar guest on|off
  python -m dispatch.notes_viewer.ar address <host> [port]     the address in the codes; the one before is kept as an old one
  python -m dispatch.notes_viewer.ar certificate <cert.pem> <key.pem>
"""
import os
import sys

from . import guest, store


def main(args):
    settings, site = store.shared, guest.shared
    try:
        if args[:1] == ["guest"] and args[1:] in (["on"], ["off"]):
            why = site.missing(settings.guest())
            if args[1] == "on" and why:
                sys.exit(f"The guest site can't be switched on. {why}")
            settings.change(lambda d: d["guest"].update(on=args[1] == "on"))
        elif args[:1] == ["address"] and len(args) in (2, 3):
            host, port = args[1].lower(), int(args[2]) if len(args) == 3 else 8443
            if not store.HOST.fullmatch(host) or not 0 < port < 65536:
                sys.exit("That isn't a host name and a port.")

            def change(d):
                g = settings.guest()
                old = [store.authority(g)] if g["host"] and (g["host"], g["port"]) != (host, port) else []
                new = store.authority({"host": host, "port": port})
                d["guest"].update(host=host, port=port, old_hosts=[h for h in dict.fromkeys(old + g["old_hosts"]) if h != new])
            settings.change(change)
        elif args[:1] == ["certificate"] and len(args) == 3:
            settings.change(lambda d: d["guest"].update(cert=os.path.abspath(args[1]), key=os.path.abspath(args[2])))
        elif args != ["status"]:
            sys.exit(__doc__)
    except (store.Bad, ValueError) as e:
        sys.exit(str(e))
    g = settings.guest()
    print("guest site:", "on" if g["on"] else "off", site.missing(g))
    print("address:   ", *(settings.bases() or ["none"]))


if __name__ == "__main__":
    main(sys.argv[1:])
