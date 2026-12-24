"""Which network a visitor comes from. This is all that is known of somebody who hasn't
signed in, so the limits for strangers count by it."""

import ipaddress


def visitor(forwarded: str | None) -> str | None:
    """From the X-Forwarded-For header, or None if there is none.

    Caddy writes the visitor's address at the end of it. Whatever stands before it came
    from the visitor, who can write anything there.
    """
    address = (forwarded or "").rpartition(",")[2].strip()
    return network(address) if address else None


def network(address: str) -> str:
    """One home or phone gets a whole /64 of IPv6 addresses, and may change within it."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return "unknown"  # all of these share one allowance
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network((ip, 64), strict=False))
    return str(ip)
