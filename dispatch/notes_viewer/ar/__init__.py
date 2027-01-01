"""The camera page (augmented reality): QR codes on things in the home, and a small live panel for each.

One front end (static/ar/) on two sites, and the server decides what each may see and do:
  owner   the companion site, /ar, behind its sign-in (routes.py)
  guest   a listener of its own with its own port and certificate, for phones on the home network, without a sign-in (guest.py)

  store.py     the settings file: panels, codes, what each role may do, the guest site's switch and address
  panels.py    a panel as a role sees it, and the actions: every request of either site goes through resolve() and act()
  house.py     Home Assistant: states, and the few service calls there are
  sources.py   the 3D printer and the server, read-only
  mac.py       the Mac this runs on, read-only
  page.py      the page itself, and its files

A code holds an address and a random id, nothing else. The id only looks up a panel here.
"""
