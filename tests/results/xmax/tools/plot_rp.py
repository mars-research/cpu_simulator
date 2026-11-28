import json, matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
S='/tmp/nix-shell.4HmaW7/claude-20023/-opt-DRAMHiT/6ee1d947-9089-4e86-ae04-f861c042caa1/scratchpad'
R='/opt/DRAMHiT/tools/uiCA/tests/results/xmax'
rows=json.load(open(f'{S}/rp_pad0.json'))
g=json.load(open('/opt/DRAMHiT/tools/uiCA/tests/xmax/ground_truth.json'))['pfo_sweep']
real={'p':g['t0']['0']['p_hwpf'],'fb_full':g['t0']['0']['fb_full_frac'],'cyc':g['t0']['0']['cycles_per_line'],'U':g['t0']['0']['U'],'late':0.257,'k':218}
plt.rcParams.update({'font.size':10,'axes.edgecolor':'#c3c2b7','axes.labelcolor':'#3d3d3a','xtick.color':'#6b6a63','ytick.color':'#6b6a63'})
P=[('p','p = overflow share (hwpf)',(0,1.05)),('fb_full','fb_full (all 16 FBs taken)',(0,1.05)),('late','late replays (cf. swpf_hit)',(0,1.05)),
   ('cyc','cycles per line',None),('U','U = mean outstanding reads',None),('k','k = wait for replay FB (cycles; real: PEBS median)',None)]
fig,axs=plt.subplots(2,3,figsize=(14,7.5),sharex=True)
x=[r['rp'] for r in rows]
for ax,(k,t,yl) in zip(axs.flat,P):
    ax.plot(x,[r[k] for r in rows],color='#2a78d6',marker='o',lw=2,ms=6,label='model, pad 0')
    ax.axhline(real[k],color='#6b6a63',ls='--',lw=1.5,label='measured, pad 0')
    ax.set_title(t,loc='left',fontsize=11,color='#1a1a19')
    ax.set_ylim(*(yl or (0,None)))
    ax.grid(axis='y',color='#e8e7e2',lw=0.8); ax.spines[['top','right']].set_visible(False)
    ax.set_xticks(x)
for ax in axs[1]: ax.set_xlabel('rp = replay delay (cycles)')
axs[0][0].legend(frameon=False,loc='lower left')
fig.suptitle('Replay model, prefetcht0 pad 0, no latency jitter: effect of rp',x=0.01,ha='left',fontsize=12,color='#1a1a19')
fig.tight_layout(); fig.savefig(f'{R}/rp_pad0.png',dpi=130,facecolor='white')
# measured p vs fb_full
fig,ax=plt.subplots(figsize=(6.5,6))
for h,c,m in (('t0','#2a78d6','o'),('t1','#eb6834','s')):
    pts=sorted((int(p),v['fb_full_frac'],v['p_hwpf']) for p,v in g[h].items())
    ax.plot([q[1] for q in pts],[q[2] for q in pts],color=c,marker=m,lw=1.5,ms=6,label=f'prefetch{h}')
    for pad,fx,py in pts:
        if pad in (0,48,120): ax.annotate(f'pad {pad}',(fx,py),xytext=(6,-10),textcoords='offset points',fontsize=8,color='#3d3d3a')
ax.plot([0,1],[0,1],color='#6b6a63',ls='--',lw=1,label='p = fb_full')
ax.set_xlabel('fb_full (l1d_pend_miss.fb_full / cycles)'); ax.set_ylabel('p (l2_rqsts.hwpf_miss / prefetches)')
ax.set_xlim(0,1); ax.set_ylim(0,1); ax.grid(color='#e8e7e2',lw=0.8); ax.spines[['top','right']].set_visible(False)
ax.legend(frameon=False,loc='upper left'); ax.set_title('Measured: overflow share vs FB-full cycles (pads 0..120)',loc='left',fontsize=11,color='#1a1a19')
fig.tight_layout(); fig.savefig(f'{R}/p_vs_fbfull.png',dpi=130,facecolor='white')
print('ok')
