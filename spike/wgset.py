# Configure a wireguard interface in the current netns via netlink (no wg-tools on the box).
import sys, base64
from pyroute2 import WireGuard
ifname, priv, port, peer_pub, allowed, endpoint = sys.argv[1:7]
wg = WireGuard()
kw = dict(private_key=priv)
if port != "-":
    kw["listen_port"] = int(port)
peer = {"public_key": peer_pub, "allowed_ips": [allowed], "persistent_keepalive": 1}
if endpoint != "-":
    h, p = endpoint.split(":")
    peer["endpoint_addr"] = h; peer["endpoint_port"] = int(p)
wg.set(ifname, peer=peer, **kw)
