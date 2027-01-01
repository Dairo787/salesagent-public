(function(){
  var d=document,h=d.documentElement,lang=h.lang||'en';h.classList.remove('no-js');
  var keys=['sun','mon','tue','wed','thu','fri','sat'],now=new Date();
  function $(s,r){return (r||d).querySelector(s)}
  function all(s,r){return [].slice.call((r||d).querySelectorAll(s))}
  function el(tag,cls,text){var e=d.createElement(tag);if(cls)e.className=cls;if(text!=null)e.textContent=text;return e}
  function pad(n){return ('0'+n).slice(-2)}
  function iso(x){return x.getFullYear()+'-'+pad(x.getMonth()+1)+'-'+pad(x.getDate())}
  function mins(t){var p=t.split(':');return p[0]*60+ +p[1]}
  function fmt(x,o){return x.toLocaleDateString(lang==='en'?'en-GB':lang,o).replace(/\.$/,'')}
  /* half-hour slots for a day; today only offers times still ahead. A close after midnight counts as 24:00 */
  function slots(x,hours){
    var o=hours[keys[x.getDay()]],out=[];if(!o||holiday(x))return out;
    var end=mins(o[1]);if(end<=mins(o[0]))end=1440;
    var from=iso(x)===iso(now)?now.getHours()*60+now.getMinutes()+30:0;
    for(var m=mins(o[0]);m+30<=end;m+=30)if(m>=from)out.push(pad(Math.floor(m/60))+':'+pad(m%60));
    return out;
  }
  function dayButton(x,on){
    var b=el('button','day');b.type='button';b.dataset.date=iso(x);b.disabled=!on;
    b.appendChild(el('span','',fmt(x,{weekday:'short'})));b.appendChild(el('b','',x.getDate()));b.appendChild(el('span','',fmt(x,{month:'short'})));
    b.setAttribute('aria-label',fmt(x,{weekday:'long',day:'numeric',month:'long'}));b.setAttribute('aria-pressed','false');return b;
  }
  function holiday(x){var k=iso(x).slice(5);return k==='12-25'||k==='01-01'}
  function press(list,on){list.forEach(function(b){b.setAttribute('aria-pressed',b===on)})}

  var rib=$('.ribbon');
  if(rib){var size=function(){h.style.setProperty('--rib',rib.offsetHeight+'px')};size();addEventListener('resize',size);if(d.fonts)d.fonts.ready.then(size)} /* the font can change how many lines it takes */
  if(!holiday(now))all('[data-today]').forEach(function(e){
    var o=JSON.parse(e.dataset.today)[keys[now.getDay()]];
    e.textContent=o?e.dataset.open+' '+o[0]+'–'+o[1]:e.dataset.closed;e.hidden=false;
  });
  all('[data-day]').forEach(function(e){if(e.dataset.day===keys[now.getDay()])e.classList.add('is-today')});

  var f=$('.book');if(f)(function(){
    var date=f.elements.date,time=f.elements.time,btn=$('.book__send',f),msg=$('.book__msg',f),sum=$('[data-sum]',f);
    var hours=JSON.parse(f.dataset.hours||'{}'),known=Object.keys(hours).length>0;
    var row=$('.days__row',f),box=$('[data-slots]',f),parts=all('option',time).map(function(o){return o.textContent}),days=[],picked='';
    btn.disabled=false;date.required=time.required=false;date.type='hidden';
    all('[data-native]',f).forEach(function(e){e.hidden=true});
    $('[data-days]',f).hidden=box.hidden=false;
    for(var i=0;i<28;i++){
      var x=new Date(now.getFullYear(),now.getMonth(),now.getDate()+i),b=dayButton(x,known?slots(x,hours).length>0:i>0&&!holiday(x));
      days.push(b);row.appendChild(b);
    }
    function chosen(k){var s=f.elements[k];return s?s.value:''}
    function show(){
      var bits=[chosen('service'),chosen('barber'),date.value&&fmt(new Date(date.value+'T12:00'),{weekday:'long',day:'numeric',month:'long'}),picked].filter(Boolean);
      sum.textContent=bits.join(' · ');sum.hidden=!date.value;
    }
    function times(){
      box.textContent='';picked='';box.classList.toggle('slots--wide',!known);
      if(!date.value){box.appendChild(el('p','slots__hint',f.dataset.pickDay));return}
      var list=known?slots(new Date(date.value+'T12:00'),hours):parts,bs=list.map(function(t){
        var b=el('button','pick',t);b.type='button';b.setAttribute('aria-pressed','false');
        b.addEventListener('click',function(){picked=t;press(bs,b);show();msg.hidden=true});box.appendChild(b);return b;
      });
    }
    function pickDay(v,scroll){
      var b=days.filter(function(x){return x.dataset.date===v&&!x.disabled})[0];if(!b)return;
      date.value=v;press(days,b);times();show();msg.hidden=true;
      if(scroll)row.scrollLeft=b.offsetLeft-row.offsetLeft;
    }
    days.forEach(function(b){b.addEventListener('click',function(){pickDay(b.dataset.date)})});
    all('.days__nav',f).forEach(function(n){n.addEventListener('click',function(){row.scrollBy({left:n.dataset.dir*row.clientWidth*.85,behavior:'smooth'})})});
    f.addEventListener('change',show);times();

    /* shortcuts from the rest of the page into the form */
    ['service','barber'].forEach(function(k){all('[data-'+k+']').forEach(function(a){a.addEventListener('click',function(){
      var s=f.elements[k];if(s){s.value=a.dataset[k];show()}
    })})});
    var q=$('[data-quick]');if(q){
      var open=days.filter(function(b){return !b.disabled}).slice(0,4),wrap=$('.quick__days',q);
      open.forEach(function(b){
        var c=b.cloneNode(true);wrap.appendChild(c);
        c.addEventListener('click',function(){pickDay(b.dataset.date,true);$('#book').scrollIntoView()});
      });
      q.hidden=!open.length;
    }

    function say(text,at){(at||f).appendChild(msg);msg.textContent=text;msg.hidden=false}
    /* a skipped step: show the message there and bring the step into view */
    function ask(text,at){
      var s=at.closest('.step');say(text,s);msg.scrollIntoView({block:'center'});
      var b=$('button:not(:disabled)',at);if(b)b.focus({preventScroll:true});
    }
    /* demo: show the owner the email this request would become. Nothing leaves the page. */
    function mail(){
      var card=el('div','mail'),dl=el('dl');card.appendChild(el('p','mail__subject',f.dataset.subject));
      var labels=JSON.parse(f.dataset.labels);
      [chosen('service'),fmt(new Date(date.value+'T12:00'),{weekday:'long',day:'numeric',month:'long'}),picked,f.elements.name.value,f.elements.phone.value,f.elements.note.value,chosen('barber')].forEach(function(v,k){
        if(v){dl.appendChild(el('dt','',labels[k]));dl.appendChild(el('dd','',v))}
      });
      card.appendChild(dl);msg.appendChild(el('p','mail__cap',f.dataset.mail));msg.appendChild(card);
    }
    f.addEventListener('submit',function(e){
      e.preventDefault();
      if(!date.value){ask(f.dataset.pickDay,row);return}
      if(!picked){ask(f.dataset.pickTime,box);return}
      if(f.hasAttribute('data-preview')){say(f.dataset.previewSent);mail();return}
      var body=new FormData(f);body.set('time',picked);btn.disabled=true;
      fetch(f.getAttribute('action'),{method:'POST',body:body}).then(function(r){
        if(!r.ok)throw 0;say(f.dataset.sent);f.reset();date.value='';press(days);times();sum.hidden=true;btn.disabled=false;
      }).catch(function(){say(f.dataset.error);btn.disabled=false});
    });
  })();

  if(!('IntersectionObserver' in window))return;
  h.classList.add('js');
  var io=new IntersectionObserver(function(es){es.forEach(function(e){if(e.isIntersecting){e.target.classList.add('is-in');io.unobserve(e.target)}})},{rootMargin:'0px 0px -6% 0px',threshold:.05});
  all('[data-reveal]').forEach(function(e){io.observe(e)});
  var dock=$('.dock');if(!dock)return;
  var hero=$('.hero'),cta=$('.cta'),s={h:!!hero,c:false};
  var o=new IntersectionObserver(function(es){es.forEach(function(e){if(e.target===hero)s.h=e.isIntersecting;else s.c=e.isIntersecting});dock.classList.toggle('is-on',!s.h&&!s.c)});
  if(hero)o.observe(hero);else dock.classList.add('is-on');
  if(cta)o.observe(cta);
})();
