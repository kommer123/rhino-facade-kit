# -*- coding: utf-8 -*-
"""Rhino 7 | IronPython 2.7 | _RunPythonScript
FacadeKit. Local read-only model survey. No selection changes, no meshing, no upload.
Run inside Rhino on a document that is already open. No external dependencies.
"""
from __future__ import division, print_function
import json
import math
import time
import traceback
import System
from System import Guid
from System.IO import File, Directory, Path, StreamWriter
from System.Text import UTF8Encoding
import Rhino as R
import Rhino.Geometry as G

VERSION = "1.2.0"
ENC = UTF8Encoding(False)
TITLE = u"FacadeKit 1.2  |  结构骨架提取"
TARGETS = (u"龙骨", u"钣金", u"铝瓦", u"卷帘门")
# Independent limits per object. Later objects always have the same quota.
MAX_DEPTH = 48
EDGE_LIMIT = 384
FACE_LIMIT = 128
MAX_VERTEX = 320
WORLD = -1
XYZ = (0, 1, 2)
I = [[1., 0., 0., 0.], [0., 1., 0., 0.], [0., 0., 1., 0.]]
ALLOWED = ('Point','PointSet','Curve','Surface','Brep','Extrusion','Mesh',
           'SubD','InstanceReference','MorphControl','Cage')

class Cancel(Exception):
    pass

def text(x):
    return u'' if x is None else unicode(x)

def fmt(x):
    if not -1.0e100 < x < 1.0e100:
        raise ValueError("Invalid or unset coordinate")
    return round(float(x), 5) + 0.0

def xyz(p, k):
    return [fmt(p.X*k), fmt(p.Y*k), fmt(p.Z*k)]

def normal(n):
    return [round(float(v), 9) for v in (n.X, n.Y, n.Z)]

def samples(n, m):
    if n <= m:
        return xrange(n)
    if m < 1:
        return ()
    if m == 1:
        return (0,)
    return [j*(n-1)//(m-1) for j in xrange(m)]

def compact(v):
    return json.dumps(v, separators=(',', ':'), ensure_ascii=False, allow_nan=False)

def writefile(path, content):
    File.WriteAllText(path, text(content), ENC)

def save_json(path, content):
    writefile(path, json.dumps(content, ensure_ascii=False, indent=2, allow_nan=False))

def inc(d, k, amount=1):
    d[k] = d.get(k, 0) + amount

def join_box(a, b):
    if b is None:
        return a
    if a is None:
        return b
    return [[fn(a[t][i], b[t][i]) for i in XYZ]
            for t,fn in enumerate((min,max))]

def midpoint(box):
    return [fmt((x+y)*0.5) for x,y in zip(*box)]

def size(box):
    return [fmt(b-a) for a,b in zip(*box)]

def affine(x, k):
    # Local and parent coordinates both use mm. Scale translation only.
    if not x.IsValid:
        raise ValueError("invalid transform")
    return [[float(x[i,j]) for j in XYZ]+[fmt(x[i,3]*k)] for i in XYZ]

def transform_box(m, box):
    # Interval arithmetic: equivalent to enclosing all 8 transformed corners.
    if not box:
        return None
    return [[fmt(r[3] + sum(fn(r[j]*box[0][j], r[j]*box[1][j]) for j in XYZ))
             for r in m] for fn in (min,max)]

def role(name, layer):
    # These are explicit labels supplied by the designer, not inferred functions.
    for st in [name]+list(reversed(layer.split('::'))):
        for key in ('keep','free','avoid'):
            if ('@'+key) in st.lower():
                return key
    return None

class Pulse(object):
    def __init__(self, doc):
        self.docid=doc.RuntimeSerialNumber
        self.next=0
        self.notice=0
    def __call__(self, n, status=u"正在提取"):
        now=time.time()
        if now < self.next:
            return
        self.next=now+0.18
        import scriptcontext as sc
        R.RhinoApp.Wait()
        if sc.escape_test(False):
            raise Cancel()
        if sc.doc is None or sc.doc.RuntimeSerialNumber != self.docid:
            raise Cancel()
        if now >= self.notice:
            R.RhinoApp.WriteLine(u"%s | %d  条记录   Esc 取消" % (status,n))
            self.notice=now+4

class Survey(object):
    def __init__(self, doc, k, scope, detail, tick, targets=TARGETS, preview=False):
        self.doc=doc
        self.k=k
        self.scope=scope
        self.targets=tuple(targets)
        self.lookup=set(targets)
        self.overview=Overview() if preview else None
        self.detail=detail
        self.tick=tick
        self.tol=max(1e-10, min(float(doc.ModelAbsoluteTolerance),0.01/k))
        self.layers={}
        self.defs={}
        self.pending=set()
        self.stats={}
        self.skip={}
        self.kinds={}
        self.notes=[]
        self.fail={}
        self.n=0
        self.bounds=None
        self.by_layer={}
        self.coverage={'breps':0, 'edges_total':0,'edges_kept':0, 'faces_total':0,
                       'faces_kept':0,'breps_with_edges':0,'breps_with_faces':0,
                       'all_edges_and_faces':0,'accurate_bounds':0,'fallback_bounds':0}
        self.sampled={}
        self.visits=0
    def problem(self, kind, ref, error):
        inc(self.fail,kind)
        if len(self.notes)<20:
            # Avoid local paths in exported diagnostics.
            self.notes.append([kind,text(ref),type(error).__name__ if error else ''])
    def budget(self, what, total, limit):
        count=min(total,limit)
        if count<total:
            inc(self.sampled,what+'_not_sampled',total-count)
        return samples(total,count)
    def layer(self, idx):
        if idx in self.layers:
            return self.layers[idx]
        ly=self.doc.Layers.FindIndex(idx)
        if ly is None:
            raise ValueError('missing layer')
        vis=bool(ly.IsVisible)
        locked=bool(ly.IsLocked)
        parent=ly.ParentLayerId
        seen=set()
        while parent!=Guid.Empty and parent not in seen:
            seen.add(parent)
            pi=self.doc.Layers.Find(parent, True)
            if pi<0:
                break
            par=self.doc.Layers.FindIndex(pi)
            if par is None:
                break
            vis=vis and bool(par.IsVisible)
            locked=locked or bool(par.IsLocked)
            parent=par.ParentLayerId
        v={'index':idx,'path':text(ly.FullPath),'visible':vis,
           'locked':locked,'count':0}
        self.layers[idx]=v
        return v
    def curve(self, c, segs):
        k=self.k
        if c.IsLinear(self.tol):
            return {'type':'line','pts':[xyz(c.PointAtStart,k),xyz(c.PointAtEnd,k)]}
        yes,cir=c.TryGetCircle(self.tol)
        if yes:
            return {'type':'circle','center':xyz(cir.Center,k),
                    'normal':normal(cir.Normal),'radius':fmt(cir.Radius*k),
                    'pts':[xyz(cir.PointAt(j*2.0*math.pi/segs),k)
                           for j in xrange(segs+1)]}
        if isinstance(c,G.PolylineCurve) and c.PointCount<=segs*2:
            return {'type':'polyline','pts':[xyz(c.Point(j),k)
                    for j in xrange(c.PointCount)]}
        interval=c.Domain
        return {'type':'curve_sample','pts':[xyz(c.PointAt(interval.ParameterAt(j/segs)),k)
                                           for j in xrange(segs+1)]}
    def face(self, f, idx, rev):
        ok,pl=f.TryGetPlane(self.tol)
        if ok:
            n=normal(pl.Normal)
            if rev:
                n=[-x for x in n]
            return {'id':idx,'type':'plane','origin':xyz(pl.Origin,self.k),'n':n}
        ok,cy=f.TryGetCylinder(self.tol)
        if ok:
            return {'id':idx,'type':'cylinder','axis_pt':xyz(cy.Center,self.k),
                    'axis_dir':normal(cy.Axis),'radius':fmt(cy.Radius*self.k)}
        # A representative tangent is not an installation plane.
        u,v=f.Domain(0).Mid,f.Domain(1).Mid
        n=normal(f.NormalAt(u,v))
        if rev:
            n=[-x for x in n]
        return {'id':idx,'type':'curved_uv','p':xyz(f.PointAt(u,v),self.k),'n':n}
    def features(self, g, r):
        k=self.k
        if isinstance(g,G.Point):
            r['P']=xyz(g.Location,k)
        elif isinstance(g,G.Curve):
            if self.budget('edge',1,1):
                r['L']=[self.curve(g,24)]
        elif isinstance(g,G.Extrusion):
            r['axis']=[xyz(g.PathStart,k),xyz(g.PathEnd,k)]
            if self.detail:
                r['L']=[]
                for j in self.budget('edge',g.ProfileCount*2,12):
                    c=g.Profile3d(j//2,float(j%2))
                    if c is not None:
                        try:
                            r['L'].append(self.curve(c,24))
                        finally:
                            c.Dispose()
        elif isinstance(g,G.Brep):
            nf,ne=g.Faces.Count,g.Edges.Count
            r['faces']=nf
            r['edges']=ne
            if not self.detail:
                return
            r['F']=[]
            r['L']=[]
            for j in self.budget('face',nf,FACE_LIMIT):
                if j%8==0:
                    self.tick(self.n)
                try:
                    f=g.Faces[j]
                    r['F'].append(self.face(f,j,f.OrientationIsReversed))
                except Cancel:
                    raise
                except Exception as e:
                    self.problem('face',r['id'],e)
            for a,j in enumerate(self.budget('edge',ne,EDGE_LIMIT)):
                if a%16==0:
                    self.tick(self.n)
                try:
                    c=self.curve(g.Edges[j],8)
                    c['id']=j
                    r['L'].append(c)
                except Exception as e:
                    self.problem('edge',r['id'],e)
        elif isinstance(g,G.Surface) and self.detail:
            if self.budget('face',1,1):
                r['F']=[self.face(g,0,False)]
            r['L']=[]
            for j in self.budget('edge',4,4):
                uv=j//2
                c=g.IsoCurve(uv,g.Domain(1-uv).ParameterAt(float(j%2)))
                if c is not None:
                    try:
                        r['L'].append(self.curve(c,20))
                    finally:
                        c.Dispose()
        elif isinstance(g,G.Mesh):
            r['vertices']=g.Vertices.Count
            r['mesh_faces']=g.Faces.Count
            if self.detail:
                r['samples']=[xyz(g.Vertices[i],k) for i in
                              self.budget('vertex',g.Vertices.Count,MAX_VERTEX)]
        elif isinstance(g,G.PointCloud):
            r['vertices']=g.Count
            if self.detail:
                r['samples']=[xyz(g[i].Location,k) for i in self.budget('vertex',g.Count,MAX_VERTEX)]
    def definition(self, idef):
        idx=int(idef.Index)
        if idx in self.pending or len(self.pending)>=MAX_DEPTH:
            self.problem('cycle_or_depth_limit',idx,None)
            return None
        if idx in self.defs:
            return self.defs[idx]
        self.pending.add(idx)
        try:
            num=idef.ObjectCount
            obj={'index':idx,'name':text(idef.Name),'box':None,
                 'source_count':num,'direct_records':0, 'leaf_count':0}
            for i in xrange(num):
                try:
                    sub=idef.Object(i)
                except Exception as e:
                    self.problem('block_member',idx,e)
                    continue
                q=self.visit(sub,idx)
                if q:
                    obj['box']=join_box(obj['box'],q.get('box'))
                    obj['direct_records']+=1
                    obj['leaf_count']+=q.get('leaf_count',1)
            if num==0:
                self.problem('empty_or_unloaded_definition',idx,None)
            self.defs[idx]=obj
            return obj
        finally:
            self.pending.discard(idx)
    def visit(self, ob, owner):
        self.visits+=1
        if self.visits%32==1:
            self.tick(self.n)
        ref=''
        if ob is None:
            self.problem('null_object',owner,None)
            return None
        try:
            if owner==WORLD and ob.IsInstanceDefinitionGeometry:
                inc(self.skip,'definition_as_root')
                return None
            kind=text(ob.ObjectType)
            if kind not in ALLOWED:
                inc(self.skip,'type_'+kind)
                return None
            at=ob.Attributes
            if owner==WORLD and at.Space==R.DocObjects.ActiveSpace.PageSpace:
                inc(self.skip,'paper_space')
                return None
            ref=text(ob.Id)
            li=int(at.LayerIndex)
            layer=self.layer(li)
            hidden=bool(ob.IsHidden or not layer['visible'])
            if self.scope!='all' and hidden:
                inc(self.skip,'hidden')
                return None
            # Apply scope to world objects, not to children of matching instances.
            # This preserves the complete visible linked geometry of those instances.
            key=layer['path'].split('::')[-1].strip()
            if self.scope in ('layers','selected'):
                key=layer['path']
            if owner==WORLD and self.scope!='selected' and key not in self.lookup:
                inc(self.skip,'outside_target_layers')
                return None
            name=text(at.Name)
            r={'id':ref,'owner':owner,'kind':kind,'layer':li}
            if hidden:
                r['hidden']=True
            if layer['locked'] or ob.IsLocked:
                r['locked']=True
            if name:
                r['name']=name
            tag=role(name,layer['path'])
            if tag:
                r['tag']=tag
            if at.GroupCount>0:
                r['groups']=[int(j) for j in at.GetGroupList()]
            if kind=='InstanceReference':
                di=ob.InstanceDefinition
                if di is None:
                    self.problem('missing_definition',ref,None)
                    return None
                t=affine(ob.InstanceXform,self.k)
                d=self.definition(di)
                if d is None:
                    return None
                r['def']=d['index']
                r['T']=t
                r['leaf_count']=d['leaf_count']
                r['box']=transform_box(t,d['box'])
                if not r['box']:
                    inc(self.skip,'empty_instance')
                    return None
            else:
                g=ob.Geometry
                if g is None:
                    self.problem('no_geometry',ref,None)
                    return None
                try:
                    box=g.GetBoundingBox(True)
                    if not box.IsValid:
                        raise ValueError('no tight bound')
                    inc(self.coverage,'accurate_bounds')
                except Cancel:
                    raise
                except Exception as ex:
                    self.problem('tight_box_fallback',ref,ex)
                    box=g.GetBoundingBox(False)
                    inc(self.coverage,'fallback_bounds')
                if not box.IsValid:
                    self.problem('invalid_box',ref,None)
                    return None
                r['box']=[xyz(box.Min,self.k),xyz(box.Max,self.k)]
                try:
                    self.features(g,r)
                except Cancel:
                    raise
                except Exception as e:
                    self.problem('feature',ref,e)
            r['center']=midpoint(r['box'])
            line=compact(r)
        except Cancel:
            raise
        except (IOError,MemoryError,System.IO.IOException,System.OutOfMemoryException):
            raise
        except Exception as e:
            self.problem('object',ref,e)
            return None
        # Disk errors must propagate, not silently drop parts.
        self.writer.WriteLine(text(line))
        self.n+=1
        layer['count']+=1
        inc(self.kinds,kind)
        if owner==WORLD:
            self.bounds=join_box(self.bounds,r['box'])
            inc(self.stats,'top_level')
            inc(self.stats,'placed_leaves',r.get('leaf_count',1))
            inc(self.by_layer, key)
            if self.overview:
                self.overview.add(r)
        if 'edges' in r and 'faces' in r:
            inc(self.coverage,'breps')
            ne=len(r.get('L',[]))
            nf=len(r.get('F',[]))
            inc(self.coverage,'edges_total',r['edges'])
            inc(self.coverage,'faces_total',r['faces'])
            inc(self.coverage,'edges_kept',ne)
            inc(self.coverage,'faces_kept',nf)
            if ne:
                inc(self.coverage,'breps_with_edges')
            if nf:
                inc(self.coverage,'breps_with_faces')
            if r['edges']==ne and r['faces']==nf:
                inc(self.coverage,'all_edges_and_faces')
        return r

    def run(self, seq, directory, unit):
        self.writer=StreamWriter(Path.Combine(directory,'parts.jsonl'),False,ENC)
        try:
            for ob in seq:
                self.visit(ob,WORLD)
        finally:
            self.writer.Dispose()
        if self.bounds is None:
            raise ValueError(u"范围内没有可见的模型空间对象。请检查预选、图层路径及父层可见性。诊断 %s" %
                             text(self.fail))
        missing=[key for key in self.targets if not self.by_layer.get(key)]
        for key in missing:
            self.problem('missing_or_empty_layer',key,None)
        manifest={
            'format':'rhino7-structural-survey','version':VERSION,'scope':self.scope,
            'mode':'sampled' if self.detail else 'envelopes',
            'source_unit':unit,'coordinate_unit':'mm','mm_per_source_unit':self.k,
            'source_tolerance_mm':float(self.doc.ModelAbsoluteTolerance)*self.k,
            'fitting_tolerance_mm':self.tol*self.k,
            'bounds_world_estimate':self.bounds,'extent_estimate':size(self.bounds),
            'record_count':self.n,'definition_count':len(self.defs),
            'assembly_counts':self.stats,'kinds':self.kinds,
            'excluded_or_filtered':self.skip,'sample_reductions':self.sampled,
            'purpose':'station_facade_supplement' if self.scope=='visible' else 'structural_survey', 'target_layers':self.targets,
            'layer_totals_top_level':self.by_layer,'missing_or_empty_layers':missing,
            'coverage':self.coverage, 'quota_per_brep':{'edge':EDGE_LIMIT,'face':FACE_LIMIT},
            'issues':self.fail,'first_issues':self.notes,
            'recheck_recommended':bool(self.fail),
            'bounds_policy':'GetBoundingBox(True) per source geometry, fast fallback if logged. Conservative transformed parent AABBs. Rounded to 0.00001 mm.',
            'coordinate_policy':'owner=-1: world. Else local definition. Recurse through def; T is a 3x4 child-to-owner affine matrix. Column points. T_world=T_parent*T_child.',
            'constraints':'No inferred motion, fit, clearance or fixed interfaces. Only explicit @keep, @avoid, @free name/layer hints.'}
        if self.overview:
            manifest['preview']=self.overview.save(self,directory)
            manifest['recheck_recommended']=bool(self.fail)
        save_json(Path.Combine(directory,'manifest.json'),manifest)
        save_json(Path.Combine(directory,'blocks.json'),[self.defs[k] for k in sorted(self.defs)])
        save_json(Path.Combine(directory,'layers.json'),[self.layers[k] for k in sorted(self.layers) if self.layers[k]['count']])
        writefile(Path.Combine(directory,'README.txt'),NOTES)
        return manifest

NOTES=u"""FacadeKit | Rhino 7 结构骨架
scope 为 visible 表示龙骨、钣金、铝瓦和卷帘门四层预设，layers 为完整图层路径，selected 为预选对象。读取模型空间中全局可见的内容，含目标图块中其他可见图层的定义几何。
如有 anchors.json、overview.svg、skeleton.3dm，它们仅表示世界坐标的轴对齐包围盒、中心与抽样框线。前视按 XZ、右视按 YZ。包围盒棱线不一定是实际产品边。
快速模式 envelopes 省略大部分边面记录，请结合 manifest.json 的 mode 判断。
先读 manifest.json 的 layer_totals_top_level、coverage、sample_reductions、missing_or_empty_layers、issues。
parts.jsonl 每行对应一个源对象，id 沿用 Rhino GUID。如与既有包合并，优先按 id 和 owner 核对后替换对应记录，勿叠加重复。
owner=-1 使用世界坐标。其余记录使用对应图块定义的局部坐标。毫米制，box=[min,max]，center 为包围盒中心。
块的 def 对应 blocks.json 的 index，子对象归属 owner=def，T 为局部到父坐标的三行四列矩阵。嵌套时 T_world=T_parent*T_child。
L 为边界采样，pts 是折线点。F 为平面、圆柱面或底层曲面切向特征，UV 域中点和基准点可能在修剪面之外。
每个 Brep 独立保留最多 384 条边和 128 个面，曲线以有限折线近似，数据不含完整拓扑及裁剪曲面。不能据此证明装配间隙或加工尺寸。
顶层图层名、块名、对象名、组号、几何位置等会随包保存，旧版 3DM 写入器还可能保留本机路径。请核对后分享。
"""

def make_zip(folder, path, names, tick):
    # Compress files via .NET streams; large files are never read all at once.
    import clr
    clr.AddReference('System.IO.Compression')
    from System.IO.Compression import ZipArchive, ZipArchiveMode, CompressionLevel
    buf=System.Array.CreateInstance(System.Byte,262144)
    stream=File.Create(path)
    try:
        archive=ZipArchive(stream,ZipArchiveMode.Create,True)
        try:
            for key in names:
                entry=archive.CreateEntry(key,CompressionLevel.Optimal)
                target=entry.Open()
                try:
                    source=File.OpenRead(Path.Combine(folder,key))
                    try:
                        while True:
                            n=source.Read(buf,0,buf.Length)
                            if not n:
                                break
                            target.Write(buf,0,n)
                            tick(0,u'压缩 '+key)
                    finally:
                        source.Dispose()
                finally:
                    target.Dispose()
        finally:
            archive.Dispose()
    finally:
        stream.Dispose()
    stream=File.OpenRead(path)
    try:
        archive=ZipArchive(stream,ZipArchiveMode.Read,True)
        try:
            for key in names:
                e=archive.GetEntry(key)
                if e is None or e.Length!=System.IO.FileInfo(Path.Combine(folder,key)).Length:
                    raise IOError('ZIP verification failed for '+key)
        finally:
            archive.Dispose()
    finally:
        stream.Dispose()

def top_objects(doc, scope):
    opts=R.DocObjects.ObjectEnumeratorSettings()
    opts.NormalObjects=True
    opts.LockedObjects=True
    opts.HiddenObjects=(scope=='all')
    opts.IdefObjects=False
    opts.DeletedObjects=False
    opts.ActiveObjects=True
    opts.ReferenceObjects=True
    opts.VisibleFilter=False
    opts.IncludeLights=False
    opts.IncludeGrips=False
    opts.SelectedObjectsFilter=(scope=='selected')
    return doc.Objects.GetObjectList(opts)

def units(doc, rs):
    unit=doc.ModelUnitSystem
    name=text(unit)
    if name.lower() not in ('none','unset','customunits','custom','customunit','nounits'):
        try:
            k=float(R.RhinoMath.UnitScale(unit,R.UnitSystem.Millimeters))
            if 0<k<1.e50:
                return k,name
        except Exception:
            pass
    k=rs.RealBox(u"当前单位不明确。1 个模型单位相当于多少毫米？",1.0,TITLE,1.e-12)
    if k is None:
        raise Cancel()
    return float(k),name+u' (manual)'

NAMES=['manifest.json','parts.jsonl','blocks.json','layers.json','README.txt']

SCOPES=(u"01   中转站预设    龙骨 / 钣金 / 铝瓦 / 卷帘门",
        u"02   自选图层       按完整路径多选",
        u"03   预选对象       仅当前选中的可见对象")
MODES=(u"01   标准    边面采样 + 线框 3DM + 三视图 + 基准",
       u"02   快速    包围盒为主 + 线框 3DM + 三视图 + 基准",
       u"03   数据    边面采样，保留原有五个文件")
PREVIEW_FILES=['anchors.json','overview.svg','skeleton.3dm']
PREVIEW_LIMIT=512
COLORS=('146B67','DB7037','3975BE','8E58A8','B04863','56833B','167C9F','98611D')


def configure(doc,rs):
    selection=rs.ListBox(list(SCOPES),u"1 / 2   采集范围。只读模型空间，自动跳过隐藏内容。",TITLE,SCOPES[0])
    if not selection:
        raise Cancel()
    scope=('visible','layers','selected')[SCOPES.index(selection)]
    targets=TARGETS
    if scope=='layers':
        paths=sorted(text(layer.FullPath) for layer in doc.Layers
                     if layer is not None and not layer.IsDeleted)
        chosen=rs.MultiListBox(paths,u"按 Ctrl 或 Shift 多选。父层不自动包含子层，请同时勾选所需子层。",TITLE)
        if not chosen:
            raise Cancel()
        targets=tuple(text(path) for path in chosen)
    if scope=='selected':
        targets=()
        if not rs.SelectedObjects():
            rs.MessageBox(u"还没有预选对象。请先选中需要采集的对象，再运行 FacadeKit。",0,TITLE)
            raise Cancel()
    mode=rs.ListBox(list(MODES),u"2 / 2   大型模型可先用快速模式检查范围。",TITLE,MODES[0])
    if not mode:
        raise Cancel()
    return scope,targets,mode!=MODES[1],mode!=MODES[2]


def corners(box):
    return [[box[(i >> j) & 1][j] for j in XYZ] for i in xrange(8)]


def datums(box):
    center=midpoint(box)
    planes=[]
    axes=[]
    for axis in XYZ:
        a,b=center[:],center[:]
        a[axis],b[axis]=box[0][axis],box[1][axis]
        axes.append({'axis':'XYZ'[axis], 'pts':[a,b]})
        for side in (0,1):
            n=[0,0,0]
            n[axis]=side*2-1
            planes.append({'normal':n,'origin':(a,b)[side]})
    return {'box':box,'extent':size(box),'center':center,'corners':corners(box),
            'centerlines':axes,'envelope_planes':planes}


def draw_model(path,bounds,layers,records,tick):
    # Build a separate in-memory file. Never add geometry to the active document.
    import clr
    clr.AddReference('System.Drawing')
    from System.Drawing import Color
    from Rhino.FileIO import File3dm
    from Rhino.DocObjects import ObjectAttributes, Layer
    model=File3dm()
    try:
        model.Settings.ModelUnitSystem=R.UnitSystem.Millimeters
        def group(name,hexcolor):
            layer=Layer()
            layer.Id=Guid.NewGuid()
            layer.Name=name
            layer.Color=Color.FromArgb(*[int(hexcolor[j:j+2],16) for j in (0,2,4)])
            model.AllLayers.Add(layer)
            return model.AllLayers.FindId(layer.Id).Index
        def wire(box,index,name):
            attr=ObjectAttributes()
            attr.LayerIndex=index
            attr.Name=name
            pts=corners(box)
            used=set()
            for i,p in enumerate(pts):
                for j in XYZ:
                    if i & (1 << j):
                        continue
                    q=pts[i | (1 << j)]
                    edge=tuple(p+q)
                    if q!=p and edge not in used:
                        a,b=G.Point3d(*p),G.Point3d(*q)
                        if model.Objects.AddLine(a,b,attr)==Guid.Empty:
                            raise IOError('cannot add wire')
                        used.add(edge)
            if not used:
                if model.Objects.AddPoint(G.Point3d(*box[0]),attr)==Guid.Empty:
                    raise IOError('cannot add point')
        wire(bounds,group(u'01 World','354154'),u'World envelope')
        layer_idx=group(u'02 Layers','DB7037')
        obj_idx=group(u'03 Samples','146B67')
        for i,row in enumerate(layers):
            if i%16==0:
                tick(i,u'图层范围')
            wire(row['box'],layer_idx,row['path'])
        for i,record in enumerate(records):
            if i%16==0:
                tick(i,u'线框预览')
            wire(record['box'],obj_idx,record['id'])
        # The path-based writer may embed the output directory in the archive.
        # Rhino 7.1+ can serialize a fresh document in memory without the path.
        if hasattr(model,'ToByteArray'):
            from Rhino.FileIO import File3dmWriteOptions
            options=File3dmWriteOptions()
            options.Version=7
            buf=model.ToByteArray(options)
            if buf is None or not buf.Length:
                raise IOError('empty 3DM export')
            File.WriteAllBytes(path,buf)
        elif not model.Write(path,7):
            raise IOError('3DM export failed')
    finally:
        model.Dispose()


def svg_overview(bounds,layers,records):
    # Only numeric geometry, a fixed palette and XML-escaped names enter the SVG.
    def esc(s):
        return (s.replace('&','&amp;').replace('<','&lt;').replace('>','&gt;'))
    def label(x,y,s,px=16,clr='#19343C',bold=400):
        out.append(u'<text x="%d" y="%d" font-size="%d" font-weight="%d" fill="%s">%s</text>' %
                   (x,y,px,bold,clr,esc(s)))
    out=[u'<svg xmlns="http://www.w3.org/2000/svg" width="1400" height="900" viewBox="0 0 1400 900">',
         u'<rect width="1400" height="900" fill="#F1F5F4"/>',
         u'<g font-family="Arial,Microsoft YaHei,sans-serif">']
    span=size(bounds)
    label(48,54,u'FacadeKit    /    结构包围盒',28,'#18363B',700)
    label(702,53,u'X   %g       Y   %g       Z   %g     mm'%tuple(span),21,'#146B67',600)
    center=midpoint(bounds)
    for title,x,y,u,v in ((u'01    前视    XZ',48,92,0,2),(u'02    右视    YZ',712,92,1,2),
                          (u'03    俯视    XY',48,464,0,1)):
        out.append('<rect x="%d" y="%d" width="640" height="352" rx="9" fill="white"/>'%(x,y))
        label(x+26,y+36,title,18,'#19343C',600)
        scale=min(564./max(1.e-10,span[u]),240./max(1.e-10,span[v]))
        def outline(box,color,weight,opacity):
            w,h=size(box)[u]*scale,size(box)[v]*scale
            cx=x+320+(midpoint(box)[u]-center[u])*scale
            cy=y+194-(midpoint(box)[v]-center[v])*scale
            w,h=max(1.,w),max(1.,h)
            out.append('<rect x="%.2f" y="%.2f" width="%.2f" height="%.2f" stroke="#%s" stroke-width="%g" fill="none" opacity="%g"/>' %
                       (cx-w/2,cy-h/2,w,h,color,weight,opacity))
        for record in records:
            outline(record['box'],'81959C',.85,.50)
        for row in layers:
            outline(row['box'],row['color'],1.8,.88)
        outline(bounds,'19343C',1,.50)
    label(730,501,u'04    顶层对象按图层统计',18,'#19343C',600)
    for i,row in enumerate(layers[:8]):
        y=544+32*i
        path=row['path']
        label(732,y,u'■',17,'#'+row['color'])
        label(766,y,path if len(path)<30 else u'…'+path[-28:],16)
        label(1255,y,str(row['count']),16,'#146B67',600)
    if len(layers)>8:
        label(730,808,u'共 %d 层，完整数据见 anchors.json'%len(layers))
    label(48,864,u'单位 mm    /    视图独立缩放    /    灰色为 %d 个抽样对象的包围盒，彩色为各层范围。不可据此判断间隙或加工尺寸。'%len(records),16,'#506871')
    out.append('</g></svg>')
    return u'\n'.join(out)


class Overview(object):
    """Keep a bounded sample of top-level boxes. Layer bounds use every object."""
    def __init__(self):
        self.rows={}
        self.records=[]
        self.stride=1
        self.count=0
    def add(self,r):
        idx=r['layer']
        row=self.rows.setdefault(idx,{'layer':idx,'box':None,'count':0,'tags':{}})
        row['box']=join_box(row['box'],r['box'])
        row['count']+=1
        if 'tag' in r:
            inc(row['tags'],r['tag'])
        if self.count%self.stride==0:
            self.records.append({'id':r['id'],'layer':idx,'box':r['box']})
            if len(self.records)>PREVIEW_LIMIT:
                self.records=self.records[::2]
                self.stride*=2
        self.count+=1
    def save(self,survey,directory):
        bounds=survey.bounds
        rows=[]
        for i,idx in enumerate(sorted(self.rows)):
            row=self.rows[idx]
            row.update(datums(row['box']))
            row['path']=survey.layers[idx]['path']
            row['color']=COLORS[i%len(COLORS)]
            rows.append(row)
        anchors={'unit':'mm','frame':'world','world':datums(bounds),'layers':rows,
                 'source':'Top-level axis-aligned bounds, not fitted surfaces or functional datums.',
                 'constraints':'Only explicit hints from names. See parts.jsonl tag, owner and layer.',
                 'sample_stride':self.stride,'samples':self.records}
        save_json(Path.Combine(directory,'anchors.json'),anchors)
        writefile(Path.Combine(directory,'overview.svg'),svg_overview(bounds,rows,self.records))
        path=Path.Combine(directory,'skeleton.3dm')
        model=False
        try:
            draw_model(path,bounds,rows,self.records,survey.tick)
            model=True
        except Cancel:
            raise
        except Exception as ex:
            survey.problem('preview_3dm','skeleton',ex)
            R.RhinoApp.WriteLine(text(traceback.format_exc()))
            if File.Exists(path):
                File.Delete(path)
        return {'model':model,'sampled_boxes':len(self.records),'stride':self.stride,
                'scope':'top-level world AABB','layer_count':len(rows)}


def main():
    import rhinoscriptsyntax as rs
    import scriptcontext as sc
    doc=sc.doc
    folder=None
    files=None
    temp=None
    packed=False
    complete=False
    try:
        scope,targets,detail,preview=configure(doc,rs)
        k,unit=units(doc,rs)
        parent=rs.BrowseForFolder(None,u"选择本机保存目录。数据包含图层名、对象标识与坐标，不会自动上传。")
        if not parent:
            return
        suffix=time.strftime('%Y%m%d_%H%M%S')+'_'+str(Guid.NewGuid())[:8]
        prefix='Rhino7_Station_Facade_'+suffix
        folder=Path.Combine(parent,prefix+'_data')
        temp=Path.Combine(parent,prefix+'.partial')
        path=Path.Combine(parent,prefix+'.zip')
        if Directory.Exists(folder) or File.Exists(path) or File.Exists(temp):
            raise IOError('output name collision')
        Directory.CreateDirectory(folder)
        files=NAMES[:]
        if preview:
            files.extend(PREVIEW_FILES)
        tick=Pulse(doc)
        survey=Survey(doc,k,scope,detail,tick,targets,preview)
        meta=survey.run(top_objects(doc,scope),folder,unit)
        members=[f for f in files if f!='skeleton.3dm' or meta['preview']['model']]
        complete=True
        try:
            make_zip(folder,temp,members,tick)
            File.Move(temp,path)
            packed=True
        except Cancel:
            raise
        except Exception as e:
            R.RhinoApp.WriteLine(text(traceback.format_exc()))
            rs.MessageBox(u"数据已完整导出，但自动压缩失败。请把以下文件夹手动压缩为 ZIP：\n%s\n\n%s" %
                          (folder,text(e)),0,TITLE)
            return
        mb=System.IO.FileInfo(path).Length/1048576.
        warning=u''
        if meta['issues']:
            warning=u"\n有 %d 项读取异常，请查看 manifest.json 的 issues。" % sum(meta['issues'].values())
        if meta['missing_or_empty_layers']:
            warning+=u"\n缺少可见内容的目标层："+u"、".join(meta['missing_or_empty_layers'])
        if preview and not meta['preview']['model']:
            warning+=u"\n3DM 预览未生成，请使用 SVG 和 JSON 查看。"
        cov=meta['coverage']
        msg=u"导出完成  |  %.2f MB\n顶层对象 %d   采集边 %d   采集面 %d%s\n\n本地 ZIP 已保存到：\n%s" % (
            mb,meta['assembly_counts']['top_level'],cov['edges_kept'],cov['faces_kept'],warning,path)
        R.RhinoApp.WriteLine(msg)
        rs.MessageBox(msg,0,TITLE)
    except (Cancel,KeyboardInterrupt):
        R.RhinoApp.WriteLine(u"本次提取已取消。")
        complete=False
    except Exception as e:
        R.RhinoApp.WriteLine(text(traceback.format_exc()))
        rs.MessageBox(u"提取未完成。%s\n可按 F2 查看命令历史中的详细信息。"%text(e),0,TITLE)
    finally:
        # Only remove scratch files that THIS run created. Keep the data
        # folder intact if a completed export could not be zipped.
        if files:
            try:
                if File.Exists(temp):
                    File.Delete(temp)
                if packed or not complete:
                    for name in files:
                        f=Path.Combine(folder,name)
                        if File.Exists(f):
                            File.Delete(f)
                    Directory.Delete(folder,False)
            except Exception:
                R.RhinoApp.WriteLine(u"临时目录保留在 "+folder)

if __name__=='__main__':
    main()
