# Print the endpoint a wireguard interface currently has for each peer.
import sys
from pyroute2 import WireGuard
for m in WireGuard().info(sys.argv[1]):
    for p in m.get_attr('WGDEVICE_A_PEERS') or []:
        e = p.get_attr('WGPEER_A_ENDPOINT'); print(f"  {e['addr']}:{e['port']}" if e else "  none")
