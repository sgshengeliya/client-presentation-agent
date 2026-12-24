"""Local dashboard for Client Presentation Agent."""
import json
from pathlib import Path
import subprocess
import sys
import socket
import pandas as pd
import streamlit as st
import plotly.express as px
from tasks.task2 import task2_gigachat as agent

ROOT = Path(__file__).resolve().parent
st.set_page_config(page_title='Client Presentation Agent', layout='wide')

def read(path):
    return json.loads((ROOT / path).read_text(encoding='utf-8'))

def metric(value, unit='ratio'):
    if value is None: return '—'
    return f'{value:.2%}' if unit == 'ratio' else f'{value:,.4g}'

def download(path, label):
    if path.is_file():
        st.download_button(label, path.read_bytes(), path.name, 'application/vnd.openxmlformats-officedocument.presentationml.presentation', key=str(path))

def bar(series, label):
    df = series.rename_axis(label).reset_index(name='Количество')
    st.plotly_chart(px.bar(df, x='Количество', y=label, orientation='h', color_discrete_sequence=['#0D9488']).update_layout(yaxis={'autorange':'reversed'}), use_container_width=True)

@st.cache_data(show_spinner=False)
def csv_data(path, modified):
    return pd.read_csv(path, encoding='utf-8-sig', dtype={'event_id':str,'news_id':str})

def analytics():
    st.title('Аналитика новостей')
    st.caption('Новостной поток · компании · отрасли · события')
    p=ROOT/'output/news_enriched.csv'; e=ROOT/'output/events.csv'
    if not p.exists() or not e.exists():
        st.info('Демонстрационный режим: локальные CSV отсутствуют. Показаны сохранённые результаты.')
        for c,n,l in zip(st.columns(4),[1880,1391,169,14],['Публикации','События','Источники','Отрасли']): c.metric(l,n)
        for c,f in zip(st.columns(2),['citations.png','sectors.png']):
            if (ROOT/'results/task1'/f).exists(): c.image(str(ROOT/'results/task1'/f))
        return
    df=csv_data(p,p.stat().st_mtime_ns); events=csv_data(e,e.stat().st_mtime_ns)
    a,b,c=st.columns(3)
    companies=a.multiselect('Компании',sorted(df.company.dropna().unique()))
    sectors=b.multiselect('Отрасли',sorted(df.sector.dropna().unique()))
    q=c.text_input('Поиск по заголовку или тексту')
    if companies: df=df[df.company.isin(companies)]
    if sectors: df=df[df.sector.isin(sectors)]
    if q: df=df[df.title.fillna('').str.contains(q,case=False,regex=False)|df.text.fillna('').str.contains(q,case=False,regex=False)]
    for c,n,l in zip(st.columns(4),[len(df),df.event_id.nunique(),df.source_clean.nunique(),df.sector.nunique()],['Публикации','События','Источники','Отрасли']): c.metric(l,n)
    st.caption('Показатели рассчитаны по выбранным публикациям. Даты в исходной ленте отсутствуют.')
    a,b=st.columns(2)
    with a:
        st.subheader('Отрасли'); bar(df.sector.value_counts().head(15),'Отрасль')
    with b:
        st.subheader('Источники'); bar(df.source_clean.value_counts().head(15),'Источник')
    ev=events[events.event_id.isin(df.event_id)].sort_values('citations',ascending=False)
    st.subheader('Наиболее цитируемые события')
    st.caption('Цитируемость события по всему исходному корпусу, а не только по фильтру.')
    bar(ev.head(10).set_index('event_id').citations,'Событие')
    st.dataframe(ev[['event_id','title','citations','publications']],hide_index=True,use_container_width=True)
    if not ev.empty:
        eid=st.selectbox('Связанные публикации',ev.event_id.tolist(),format_func=lambda x: f'{x} — {ev.loc[ev.event_id==x,"title"].iloc[0][:100]}')
        st.dataframe(csv_data(p,p.stat().st_mtime_ns).loc[lambda d:d.event_id==eid,['title','source','text']],hide_index=True,use_container_width=True)

def presentations():
    st.title('Генерация презентаций')
    st.caption('Подбор материалов и подготовка редактируемого PowerPoint')
    try:
        with socket.create_connection(('127.0.0.1',9200),timeout=.5): available=True
    except OSError: available=False
    key=bool(agent.setting('GIGACHAT_API_KEY'))
    a,b=st.columns(2); a.metric('OpenSearch','Порт доступен' if available else 'Недоступен'); b.metric('GigaChat','Ключ настроен' if key else 'Нет ключа')
    st.caption('Доступность индекса и API проверяется при соответствующем запуске.')
    try: clients=list(read('data/clients.json'))
    except (OSError,ValueError): clients=[]
    if clients:
        client=st.selectbox('Клиент',clients)
        custom=st.text_input('Свой запрос (необязательно)',placeholder=f'Подготовь презентацию о {client}')
        query=custom.strip() or f'Подготовь презентацию о {client}'
        a,b=st.columns(2)
        if a.button('Предпросмотр материалов',disabled=not available):
            st.session_state.pop('preview',None)
            try:
                with st.spinner('Поиск и проверка материалов…'):
                    _,ctx=agent.get_context(query); facts,_=agent.plan.prepare(ctx)
                st.session_state.preview=(query,facts)
            except Exception: st.error('Не удалось подготовить материалы. Проверьте запрос, данные и индекс.')
        consent=st.checkbox('Подтверждаю разрешение на обработку данных и расход токенов GigaChat')
        if b.button('Сгенерировать PPTX',type='primary',disabled=not (available and key and consent)):
            st.session_state.pop('generated',None)
            try:
                with st.spinner('Подбор → генерация → проверка → сборка PPTX…'):
                    path=agent.run(query)
                st.session_state.generated=(query,str(path))
            except agent.RunError as exc: st.error(str(exc))
            except Exception: st.error('Генерация не завершена. Проверьте локальную конфигурацию.')
        if st.session_state.get('preview',(None,))[0]==query:
            facts=st.session_state.preview[1]; st.subheader(facts['client']); st.write(facts['profile'])
            for item in facts['products']:
                with st.container(border=True):
                    st.markdown('**'+item['name']+'**'); st.caption('Требуется уточнение потребности' if item['conditional'] else 'Подтверждённая тема'); st.write(item['reason'])
            st.subheader('Новости')
            if not facts['news']: st.info('Релевантных новостей нет.')
            for item in facts['news']: st.write(item['summary']); st.caption(item['source'])
        if st.session_state.get('generated',(None,))[0]==query:
            path=Path(st.session_state.generated[1]); info=json.loads(path.with_name('run.json').read_text())
            st.success('Презентация готова')
            for c,k,l in zip(st.columns(5),['slide_count','product_count','news_count','elapsed_seconds','total_tokens'],['Слайды','Продукты','Новости','Время, с','Токены']): c.metric(l,info.get(k) if info.get(k) is not None else '—')
            st.write('Режим:',info.get('generation_mode'),'· Полный fallback:', 'да' if info.get('fallback_used') else 'нет')
            st.caption('Локальные замены вопросов: '+str(sum(len(a.get('fallback_fields') or []) for a in info.get('attempts',[]))))
            download(path,'Скачать новую презентацию')
    else: st.info('Клиентская база отсутствует. Доступны готовые примеры.')
    st.divider(); st.subheader('Готовые презентации')
    for c,name,file in zip(st.columns(2),['Аэрофлот','РЖД'],['aeroflot.pptx','rzd.pptx']):
        with c: st.write(name); download(ROOT/'results/task2'/file,'Скачать PPTX')

def comparison_table(metrics):
    rows=[{'Метрика':k,'Baseline':metric(v.get('baseline'),v.get('unit')),'Candidate':metric(v.get('candidate'),v.get('unit')),'Пар':v.get('paired_cases'),'Статус':v.get('status')} for k,v in metrics.items()]
    st.dataframe(pd.DataFrame(rows),hide_index=True,use_container_width=True)

def execute(args):
    p=subprocess.run([sys.executable,'-B',*args],cwd=ROOT,capture_output=True,text=True,timeout=600,check=True)
    path=Path(p.stdout.strip().splitlines()[-1]); path=path if path.is_absolute() else ROOT/path
    if not path.resolve().is_relative_to((ROOT/'output/task3').resolve()): raise ValueError('Invalid report path')
    return path

def validation():
    st.title('Валидация агента'); st.caption('Baseline и Candidate · качество и надёжность')
    try: agg=read('results/task3/aggregates.json'); syn=read('results/task3/synthetic-comparison.json')
    except (OSError,ValueError): st.error('Сохранённые отчёты отсутствуют.'); return
    mode=st.radio('Новый эксперимент',['synthetic','retrieval'],horizontal=True,format_func=lambda x:'Синтетический' if x=='synthetic' else 'Клиентский')
    if st.button('Запустить сравнение без GigaChat'):
        st.session_state.pop('comparison',None)
        try:
            with st.spinner('Оценка Baseline и Candidate…'):
                base=['tasks/task3/evaluate.py',mode,'--k','3']; old=execute(base+['--retrieval-module','tasks/task3/baseline/task2_retrieval.py']); new=execute(base+(['--replay',str(old)] if mode=='retrieval' else [])); result=execute(['tasks/task3/compare.py',str(old),str(new),'--component','retrieval']); st.session_state.comparison=(mode,str(result))
        except Exception: st.error('Сравнение не завершено. Проверьте зависимости, а для клиентского режима — эталон и индекс.')
    if st.session_state.get('comparison',(None,))[0]==mode:
        p=Path(st.session_state.comparison[1]); d=json.loads(p.read_text()); st.success(d['summary']); comparison_table(d['metrics'])
    t1,t2,t3=st.tabs(['Синтетические сценарии','Реальные клиенты','Исторические генерации'])
    with t1:
        st.caption('Целевые сценарии, не общая точность агента.')
        for c,k,l in zip(st.columns(3),['improved','degraded','unchanged'],['Улучшения','Регрессии','Без изменений']): c.metric(l,len(syn['cases'][k]))
        rows=[{'Метрика':l,'Версия':v,'Доля':syn['metrics'][k][v]} for k,l in [('case_success','Все сценарии'),('product_case_success','Подбор продуктов')] for v in ['baseline','candidate']]
        st.plotly_chart(px.bar(rows,x='Метрика',y='Доля',color='Версия',barmode='group',color_discrete_sequence=['#64748B','#0D9488']).update_yaxes(tickformat='.0%'),use_container_width=True); comparison_table(syn['metrics'])
    with t2:
        st.info('8 клиентов; предварительная разметка, неполный эталон новостей. Качество отбора не изменилось.'); comparison_table(agg['retrieval']['metrics'])
    with t3:
        st.caption('5 исторических запусков, не контролируемое сравнение промптов.')
        st.dataframe(pd.DataFrame([{'Метрика':k,'Доля':metric(v.get('micro'),v['unit']),'Сумма':metric(v.get('total'),v['unit']),'Медиана':metric(v.get('median'),v['unit']),'Наблюдений':v['applicable'],'Тип':v['type']} for k,v in agg['historical']['metrics'].items()]),hide_index=True,use_container_width=True)

st.sidebar.title('Client Presentation Agent')
st.sidebar.caption('Аналитическая платформа')
page=st.sidebar.radio('Раздел',['Аналитика новостей','Генерация презентаций','Валидация агента'],index=1)
st.sidebar.divider(); st.sidebar.caption('OpenSearch · GigaChat · PowerPoint')
{'Аналитика новостей':analytics,'Генерация презентаций':presentations,'Валидация агента':validation}[page]()
