from pathlib import Path
import importlib.util,re,json,sys,html
root=Path(__file__).resolve().parents[2]
spec=importlib.util.spec_from_file_location('builder',root/'bilingua-vertical-pdf/build_dual_pdf.py');m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
original=m.parse_md_toc
original_html=m.build_html
base_inline=m.inline
# 现有构建器只处理单星号；先保留粗体片段，再渲染其内部斜体与脚注。
def rich_inline(text,reg=None):
 bold=[]
 def capture(x):
  bold.append(x.group(1));return f'REVIEWBOLDTOKEN{len(bold)-1}Z'
 value=re.sub(r'\*\*(.+?)\*\*(?!\*)',capture,text)
 value=base_inline(value,reg)
 for i,fragment in enumerate(bold):
  value=value.replace(f'REVIEWBOLDTOKEN{i}Z','<strong>'+base_inline(fragment,reg)+'</strong>')
 return value
m.inline=rich_inline
toc_meta={}
entry_depth=[]
saved_labels=[]
layout=None
if '--toc-layout' in sys.argv:
 i=sys.argv.index('--toc-layout')
 layout=json.loads(Path(sys.argv[i+1]).read_text())
 del sys.argv[i:i+2]
base_toc_item=m.toc_item
def hierarchical_item(zh,original,page,target=None,author_zh='',author_original=''):
 if not target:return base_toc_item(zh,original,page,target,author_zh,author_original)
 level=toc_meta[m.norm(original)]['depth']
 if original.endswith(', par Marcel Gauchet'):
  original=original.removesuffix(', par Marcel Gauchet')
  zh=re.sub(r'，马塞尔·戈谢（Marcel Gauchet）著$','',zh)
  author_zh='马塞尔·戈谢';author_original='Marcel Gauchet'
 value=base_toc_item(zh,original,page,target,author_zh,author_original)
 return value.replace('class="toc-item"',f'class="toc-item toc-level-{level}"',1)
def ordered_page_map(pdf_path,toc_entries):
 """按目录链接的阅读顺序回填页码。同名标题不能挤进同一个题名键。"""
 import pymupdf as fitz
 targets=[]
 with fitz.open(pdf_path) as doc:
  for page in doc:
   if 'Contents ·' not in page.get_text():continue
   links=sorted(page.get_links(),key=lambda link:(link['from'].y0,link['from'].x0))
   for link in links:
    if link['kind'] not in (fitz.LINK_GOTO,fitz.LINK_NAMED) or not 0<=link.get('page',-1)<len(doc):
     raise ValueError('目录含无效的内部链接')
    targets.append(link['page']+1)
 if len(targets)!=len(toc_entries):
  raise ValueError(f'目录链接数量不一致: {len(targets)} / {len(toc_entries)}')
 class PageMap:
  """按下标保存页码，同时让题名检索保持旧行为。同名题名取最后一次。"""
  def __init__(self,pages,titles):
   self.by_index=list(pages);self.titles=list(titles)
  def __eq__(self,other):
   return hasattr(other,'by_index') and self.by_index==other.by_index
  def __contains__(self,key):
   if isinstance(key,str):return key in self.titles
   return isinstance(key,int) and 0<=key<len(self.by_index)
  def __getitem__(self,key):
   if isinstance(key,int):return self.by_index[key]
   hits=[self.by_index[i] for i,title in enumerate(self.titles) if title==key]
   if not hits:raise KeyError(key)
   return hits[-1]
  def get(self,key,default=None):
   try:return self[key]
   except (KeyError,IndexError):return default
  def __iter__(self):return iter(range(len(self.by_index)))
  def __len__(self):return len(self.by_index)
  def __bool__(self):return bool(self.by_index)
  def __repr__(self):return repr({i:page for i,page in enumerate(self.by_index)})
 return PageMap(targets,[en for en,_ in toc_entries])
m.page_map=ordered_page_map
m.toc_item=hierarchical_item
def clean_title(t):
 notes=[]
 def keep(x):notes.append(x[0]);return f'@@NOTE{len(notes)-1}@@'
 t=re.sub(r'\[\^[^\]]+\]',keep,t).replace('*','')
 for i,n in enumerate(notes):t=t.replace(f'@@NOTE{i}@@',n)
 return t
def heading_ids(src):
 kinds=('h1','h2','h3') if sum(m.classify(s)=='h1' for s in src)>1 else ('h2','h3')
 ids=[];counter=0
 for s in src:
  if m.classify(s) in kinds:
   counter+=1;ids.append(f'h{counter}')
 return ids
def clean_html(src,zh,entries,pages,*args,**kwargs):
 # 构建器会把同名标题的中文都改成第一次出现。这里改回各自行自己的标题。
 if len(saved_labels)==len(entries):
  entries=[(en,clean_title(label)) for en,label in saved_labels]
 else:
  entries=[(en,clean_title(label)) for en,label in entries]
 value=original_html(src,zh,entries,pages,*args,**kwargs)
 if layout:
  bounds=[0,*layout['navigation_breaks'],len(entries)]
  if bounds!=sorted(set(bounds)):raise ValueError('目录分页位置无效')
  if len(entry_depth)!=len(entries):raise ValueError('目录层级与条目数量不一致')
  for pos in bounds[1:-1]:
   if entry_depth[pos]!=0:raise ValueError('分页切断章与小节的关系')
  ids=heading_ids(src)
  if len(ids)!=len(entries):raise ValueError(f'目录条目与正文标题数量不一致: {len(entries)} / {len(ids)}')
  seen={};parent_en=parent_zh='';rows=[];use_index=bool(pages) and all(isinstance(k,int) for k in pages)
  for i,(en,zh_label) in enumerate(entries):
   en_display=re.sub(r'\[\^[^\]]+\]','',en).strip()
   zh_display=re.sub(r'\[\^[^\]]+\]','',zh_label).strip()
   en_show,zh_show=en_display,zh_display
   # 同名标题用前一个篇章题名区分显示和跳转目标，正文标题本身不改。
   if m.norm(en_display) in seen:
    pen,pzh=(parent_en,parent_zh) if parent_en else (f'第{i+1}项',f'第{i+1}项')
    en_show,zh_show=f'{en_display} — {pen}',f'{zh_display} — {pzh}'
    n=2
    while m.norm(en_show) in seen:
     en_show,zh_show=f'{en_display} — {pen} ({n})',f'{zh_display} — {pzh} ({n})'
     n+=1
   seen[m.norm(en_show)]=entry_depth[i]
   toc_meta[m.norm(en_show)]={'depth':entry_depth[i]}
   if entry_depth[i]==0:parent_en,parent_zh=en_display,zh_display
   page=pages[i] if use_index else '·'
   rows.append(hierarchical_item(zh_show,en_show,page,ids[i]))
  sheets=''.join(m.toc_sheet(rows[a:b],'目录','Contents · 页码为 PDF 页序，点击条目可跳转',a>0)
                 for a,b in zip(bounds,bounds[1:]))
  value=re.sub(r'<section class="toc ">.*?</section>','',value,flags=re.S)
  # 导航插在封面后、正文前；正文起点为 cover 的关闭标签。
  match=re.search(r'(<div class="cover">.*?<div class="edition">.*?</div>\s*</div>)(\s*)',value,re.S)
  if not match:raise ValueError('无法定位封面后的目录位置')
  value=value[:match.end()]+sheets+value[match.end():]
 css='''
.toc-item { margin: 0 4mm 2.5mm; }
.toc-level-0 { margin-top: 3mm; }
.toc-level-0 .toc-zh { font-weight: 700; }
.toc-level-0 .toc-en { font-weight: 600; color: #252525; }
.toc-level-1 .toc-text { padding-left: 6mm; }
.toc-level-2 .toc-text { padding-left: 12mm; }
.toc-level-1, .toc-level-2 { font-size: 10pt; }
.toc-level-1 .toc-en, .toc-level-2 .toc-en { font-size: 9pt; }
.toc .toc-item:first-of-type { margin-top: 0; }
.toc-author { margin-top: 1mm; font-size: 9pt; }
'''
 value=value.replace('</style>',css+'</style>')
 value=value.replace('.heading { break-inside: avoid;', '.heading { break-inside: avoid; break-after: avoid;')
 value=value.replace('.heading.section3 { margin: 5mm 0 1.5mm;', '.heading.section3 { margin: 3mm 0 0.6mm;')
 blank='<div class="row blank"><div class="cell"></div><div class="cell gap"><div class="rule"></div></div><div class="cell"></div></div>'
 # 空行不能成为标题后需要保持同页的唯一对象。
 value=re.sub(r'(<div class="heading [^"]+" id="[^"]+">.*?<div class="h-en">.*?</div></div>)\s*'+re.escape(blank),r'\1',value,flags=re.S)
 return value
m.build_html=clean_html
# 由正文标题生成完整导航；相同标题必须先区分目标。
def complete_toc(src,zh):
 _,end=original(src,zh);entries=[];seen=set();headings=[]
 entry_depth.clear();saved_labels.clear();toc_meta.clear()
 kinds=('h1','h2','h3') if sum(m.classify(s)=='h1' for s in src[end+1:])>1 else ('h2','h3')
 for n,(s,z) in enumerate(zip(src[end+1:],zh[end+1:]),end+2):
  if m.classify(s) not in kinds:continue
  en=clean_title(s.lstrip('#').strip());key=m.norm(en)
  if key in seen and not layout:raise ValueError('重复目录题名需设置唯一目标，不能默认跳到首项：'+en)
  level=len(re.match(r'^#+',s)[0]);depth=max(0,level-2)
  headings.append({'source_line':n,'level':level,'title':s.lstrip('#').strip()})
  entry_depth.append(depth);toc_meta[key]={'depth':depth}
  seen.add(key);label=z.lstrip('#').strip()
  saved_labels.append((en,label));entries.append((en,label))
 if layout and headings!=layout['expected_headings']:raise ValueError('目录标题或层级已变化，须重新核实布局清单')
 return entries,end
m.parse_md_toc=complete_toc
m.main()
