"""Read-only Docker/kernel inventory candidate. No default Docker socket.

All reads are supplied by the disposable caller. No production launcher.
"""
import ipaddress
import re
from ibkr_ops46_endpoint import validate

def full_id(value):
    if not isinstance(value,str) or not re.fullmatch("[0-9a-f]{64}",value):
        raise ValueError("full identity required")
    return value

def collect(network_id, bridge, roles, inspect_network, inspect_container, links, peer_links):
    full_id(network_id)
    if set(roles)!={"diag","gateway"} or len(set(roles.values()))!=2:
        raise ValueError("exact two roles required")
    if not re.fullmatch("[a-zA-Z0-9_]{1,15}",bridge):
        raise ValueError("invalid bridge")
    for cid in roles.values(): full_id(cid)
    def read_once():
        net=inspect_network(network_id)
        if net["Id"]!=network_id or net["Driver"]!="bridge" or net["Scope"]!="local" or net["Internal"] is not True or net["EnableIPv6"] is not False:
            raise ValueError("network isolation drift")
        if net["Options"].get("com.docker.network.bridge.name")!=bridge:
            raise ValueError("bridge identity drift")
        members=net["Containers"]
        if set(members)!=set(roles.values()):
            raise ValueError("membership drift")
        host=links()
        by_index={x["ifindex"]:x for x in host}
        if len(by_index)!=len(host):
            raise ValueError("duplicate host index")
        result={}
        for role,cid in roles.items():
            c=inspect_container(cid)
            if c["Id"]!=cid or c["State"]["Running"] is not True or c["HostConfig"]["RestartPolicy"]["Name"]!="no":
                raise ValueError("container state drift")
            pid=c["State"]["Pid"]
            if not isinstance(pid,int) or pid<=1: raise ValueError("invalid pid")
            matches=[v for v in c["NetworkSettings"]["Networks"].values() if v["NetworkID"]==network_id]
            if len(matches)!=1: raise ValueError("missing endpoint")
            ep=matches[0]; member=members[cid]
            if full_id(ep["EndpointID"])!=member["EndpointID"] or ep["MacAddress"]!=member["MacAddress"] or ep["IPAddress"]!=str(ipaddress.IPv4Interface(member["IPv4Address"]).ip):
                raise ValueError("inventory disagreement")
            peers=[x for x in peer_links(pid) if x.get("address")==ep["MacAddress"] and ep["IPAddress"] in [a.get("local") for a in x.get("addr_info",[]) if a.get("family")=="inet"]]
            if len(peers)!=1: raise ValueError("ambiguous peer")
            peer=peers[0]; veth=by_index.get(peer.get("link_index"))
            if not veth or veth.get("link_index")!=peer["ifindex"] or veth.get("master")!=bridge or veth.get("linkinfo",{}).get("info_kind")!="veth":
                raise ValueError("veth binding mismatch")
            result[role]=dict(id=cid,network=network_id,endpoint=ep["EndpointID"],veth=veth["ifname"],mac=ep["MacAddress"],ip=ep["IPAddress"])
        validate(result,result)
        return result
    first=read_once()
    if read_once()!=first: raise ValueError("inventory changed during collection")
    return first
