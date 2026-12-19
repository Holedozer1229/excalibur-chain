"""Exact-sign GLV orbit kangaroo (toy-scale mechanism, honestly bounded).

Factor-tagged distinguished points + orbit-invariant jump choice.
Candidate: secret = f_tame*d_tame/f_wild - d_wild (mod n), verified
strictly cand*G == target; no -cand fallback. Classical generic-group
bound still applies: expected ~sqrt(interval/6) steps at best.
"""
import hashlib, random
from wz_secp_orbit import scalar_mult, point_add, canonical_point, N_SECP
G=(0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798,
   0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8)
def _is_dp(k,bits): return hashlib.sha256(k.to_bytes(32,'big')).digest()[0] >> (8-bits) == 0
def solve(target, lo, hi, *, seed=7, dp_bits=6, max_steps=2_000_000):
    width=hi-lo; mean_jump=max(2,int(width**0.5)//2)
    rng=random.Random(seed)
    jumps=[rng.randrange(1,2*mean_jump) for _ in range(32)]
    jump_pts=[scalar_mult(j,G) for j in jumps]
    mid=(lo+hi)//2
    tame=scalar_mult(mid,G); tdist=mid; wild=target; wdist=0
    dps={}; steps=0
    while steps<max_steps:
        for herd in ('t','w'):
            pt=tame if herd=='t' else wild
            c,fac,_=canonical_point(pt); k=c[0]
            if _is_dp(k,dp_bits):
                dist=tdist if herd=='t' else wdist
                if k in dps and dps[k][0]!=herd:
                    h0,d0,f0=dps[k]
                    ft,dt,fw,dw=(fac,dist,f0,d0) if herd=='t' else (f0,d0,fac,dist)
                    cand=(ft*dt*pow(fw,-1,N_SECP)-dw)%N_SECP
                    if scalar_mult(cand,G)==target:
                        return {"secret":cand,"steps":steps,"exact":True}
                dps[k]=(herd,dist,fac)
            j=k%32
            npt=point_add(pt,jump_pts[j]); steps+=1
            if herd=='t': tame,tdist=npt,tdist+jumps[j]
            else: wild,wdist=npt,wdist+jumps[j]
    return {"secret":None,"steps":steps,"exact":False}
