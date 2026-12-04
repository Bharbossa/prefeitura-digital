from fastapi import APIRouter, Depends, HTTPException, status, UploadFile, File, Form, Response
from sqlalchemy import func, or_
from sqlalchemy.orm import Session
from typing import List, Optional
import os
import uuid
import shutil
from datetime import datetime, timedelta, time, date

from ..database import get_db
from ..models.schema import Usuario, AdminSecretaria, Agendamento, LogAuditoria, Secretaria, FileStorage
import io
from ..models.pydantic_schemas import AgendamentoCreate, AgendamentoResponse
from ..core.auth_deps import get_current_user, get_current_admin, get_general_admin
from ..utils.sms_service import send_status_sms, get_confirmed_message, get_cancelled_message, get_refused_message
from ..utils.notification_helper import notify_admins_of_new_record
from ..core.utils import generate_protocol, get_brasilia_time, generate_ticket_number
from sqlalchemy.orm import joinedload

router = APIRouter()

UPLOAD_DIR = "uploads"
if not os.path.exists(UPLOAD_DIR):
    os.makedirs(UPLOAD_DIR)

def save_upload_file(upload_file: UploadFile, db_sql: Session) -> str:
    allowed_extensions = {'.jpg', '.jpeg', '.png', '.webp', '.pdf', '.txt', '.heic', '.heif'}
    file_ext = os.path.splitext(upload_file.filename)[1].lower()
    if file_ext not in allowed_extensions:
        raise HTTPException(status_code=400, detail=f"Extensão de arquivo '{file_ext}' não permitida.")
        
    file_id = str(uuid.uuid4())
    content = upload_file.file.read()
    
    # Compress images to save space in the DB
    if file_ext in {'.jpg', '.jpeg', '.png', '.webp', '.heic', '.heif'}:
        try:
            from PIL import Image
            img = Image.open(io.BytesIO(content))
            # Convert to RGB if necessary
            if img.mode in ("RGBA", "P"): img = img.convert("RGB")
            # Resize if too large
            img.thumbnail((1200, 1200))
            output = io.BytesIO()
            img.save(output, format="JPEG", quality=75)
            content = output.getvalue()
            file_ext = ".jpg" # Force jpg
            upload_file.content_type = "image/jpeg"
        except ImportError:
            pass # Pillow not installed, save as is
        except Exception:
            pass # Failed to compress, save as is
            
    content_type = upload_file.content_type or "application/octet-stream"
    
    new_file = FileStorage(
        id=file_id,
        filename=f"{file_id}{file_ext}",
        content_type=content_type,
        data=content
    )
    db_sql.add(new_file)
    db_sql.commit()
    
    # Return relative path for frontend
    return f"api/files/{file_id}"


def is_maquina_agendamento(secretaria_id: Optional[int], tipo: Optional[str], assunto: Optional[str], db_sql: Session) -> bool:
    texto = f"{tipo or ''} {assunto or ''}".lower()
    if any(k in texto for k in ["máquina", "maquina", "trator", "retroescavadeira", "patrulha mecanizada", "grade aradora", "silagem"]):
        return True
    if secretaria_id:
        sec = db_sql.query(Secretaria).filter(Secretaria.id == secretaria_id).first()
        if sec and any(k in (sec.nome or '').lower() for k in ["agricultura", "máquina", "maquina"]):
            if any(k in texto for k in ["máquina", "maquina", "serviço de trator", "corte de terra"]):
                return True
    return False

@router.post("", response_model=AgendamentoResponse)
def criar_agendamento(agend: AgendamentoCreate, current_user = Depends(get_current_user), db_sql: Session = Depends(get_db)):
    if getattr(current_user, "tipo_usuario_verificado", "") != "cidadao":
        raise HTTPException(status_code=403, detail="Apenas cidadãos podem criar agendamentos pelo perfil.")

    protocolo = generate_protocol()
    
    # Auto-resolução da secretaria_id se omitida, 0 ou se for Bolsa Família
    tipo_lower = (agend.tipo or "").lower()
    assunto_lower = (agend.assunto or "").lower()

    if "bolsa" in tipo_lower or "bolsa" in assunto_lower:
        sec_bf = db_sql.query(Secretaria).filter(
            func.lower(Secretaria.nome).like("%assist%social%") |
            func.lower(Secretaria.nome).like("%social%") |
            func.lower(Secretaria.nome).like("%bolsa%")
        ).first()
        if sec_bf:
            agend.secretaria_id = sec_bf.id

    if not agend.secretaria_id or agend.secretaria_id == 0:
        if "bolsa" in tipo_lower or "social" in tipo_lower:
            sec_bf = db_sql.query(Secretaria).filter(
                func.lower(Secretaria.nome).like("%assist%social%") |
                func.lower(Secretaria.nome).like("%social%") |
                func.lower(Secretaria.nome).like("%bolsa%")
            ).first()
            if sec_bf:
                agend.secretaria_id = sec_bf.id
        elif is_maquina_agendamento(agend.secretaria_id, agend.tipo, agend.assunto, db_sql) or "agrícola" in tipo_lower or "agricola" in tipo_lower or "máquina" in tipo_lower or "maquina" in tipo_lower:
            sec_agri = db_sql.query(Secretaria).filter(func.lower(Secretaria.nome).like("%agri%")).first()
            if sec_agri:
                agend.secretaria_id = sec_agri.id
        elif "consulta" in tipo_lower or "saúde" in tipo_lower or "saude" in tipo_lower or "hospital" in assunto_lower or "posto" in assunto_lower:
            sec_saude = db_sql.query(Secretaria).filter(func.lower(Secretaria.nome).like("%saúde%") | func.lower(Secretaria.nome).like("%saude%")).first()
            if sec_saude:
                agend.secretaria_id = sec_saude.id
        elif "viagem" in tipo_lower:
            sec_gar = db_sql.query(Secretaria).filter(func.lower(Secretaria.nome).like("%garag%")).first()
            if sec_gar:
                agend.secretaria_id = sec_gar.id
        elif "concurso" in tipo_lower:
            sec_cult = db_sql.query(Secretaria).filter(func.lower(Secretaria.nome).like("%cultura%")).first()
            if sec_cult:
                agend.secretaria_id = sec_cult.id
        
        # Fallback de segurança se ainda estiver vazio
        if not agend.secretaria_id or agend.secretaria_id == 0:
            primeira_sec = db_sql.query(Secretaria).first()
            if primeira_sec:
                agend.secretaria_id = primeira_sec.id

    # Identifica se a solicitação atual é de máquina agrícola (independente de qual máquina)
    is_solicitacao_maquina = is_maquina_agendamento(agend.secretaria_id, agend.tipo, agend.assunto, db_sql)

    if agend.tipo == "Bolsa Família" or "bolsa" in tipo_lower:
        data_hora_nova = agend.data_hora.replace(tzinfo=None)
        if data_hora_nova.time() > time(11, 30):
            raise HTTPException(
                status_code=400,
                detail="O horário limite para agendamento do Bolsa Família é até às 11:30. Após esse horário não é possível agendar."
            )

        # Limite de 15 senhas por dia para o Bolsa Família
        data_escolhida = data_hora_nova.date()
        inicio_dia = datetime.combine(data_escolhida, time.min)
        fim_dia = datetime.combine(data_escolhida, time.max)
        
        agendamentos_dia = db_sql.query(Agendamento).filter(
            Agendamento.tipo == "Bolsa Família",
            Agendamento.data_hora >= inicio_dia,
            Agendamento.data_hora <= fim_dia
        ).all()
        
        agendamentos_ativos = [a for a in agendamentos_dia if (a.status or "").lower() not in ["cancelado", "recusado"]]
        count = len(agendamentos_ativos)
        if count >= 15:
            raise HTTPException(status_code=400, detail="Limite diário de 15 agendamentos para Bolsa Família atingido para esta data.")
            
        for a in agendamentos_ativos:
            if a.data_hora:
                diff_segundos = abs((a.data_hora - data_hora_nova).total_seconds())
                if diff_segundos < 1800:
                    raise HTTPException(
                        status_code=400, 
                        detail=f"O horário selecionado está indisponível. Já existe um agendamento às {a.data_hora.strftime('%H:%M')}. Escolha um horário com pelo menos 30 minutos de diferença."
                    )
        
        senha = f"BF-{count + 1:02d}"
    elif is_solicitacao_maquina:
        data_escolhida = agend.data_hora.date()

        # Trava até o mês de Março de 2027 (todas as datas preenchidas)
        from datetime import date
        if data_escolhida < date(2027, 4, 1):
            raise HTTPException(
                status_code=400,
                detail="Todas as datas até o mês de Março de 2027 já foram preenchidas. O agendamento de máquinas agrícolas está liberado apenas a partir de 01/04/2027."
            )
        
        # 1. Trava de 1 agendamento por dia no sistema para a máquina (limite da frota/dia)
        agendamentos_dia = db_sql.query(Agendamento).filter(
            func.date(Agendamento.data_hora) == data_escolhida,
            func.lower(Agendamento.status) != "cancelado"
        ).all()

        for a in agendamentos_dia:
            if is_maquina_agendamento(a.secretaria_id, a.tipo, a.assunto, db_sql):
                raise HTTPException(
                    status_code=400,
                    detail="A máquina agrícola já está agendada para este dia. Escolha outra data disponível."
                )

        # 2. Trava de 1 agendamento por mês (mínimo 30 dias de intervalo) por usuário (INDEPENDENTE DA MÁQUINA)
        agendamentos_usuario = db_sql.query(Agendamento).filter(
            Agendamento.usuario_id == current_user.id,
            func.lower(Agendamento.status) != "cancelado"
        ).order_by(Agendamento.data_hora.desc()).all()

        maquinas_usuario = [a for a in agendamentos_usuario if is_maquina_agendamento(a.secretaria_id, a.tipo, a.assunto, db_sql)]

        for ag in maquinas_usuario:
            data_ag = ag.data_hora.date()
            data_criacao = ag.criado_em.date() if ag.criado_em else data_ag

            mesmo_mes = (data_escolhida.year == data_ag.year and data_escolhida.month == data_ag.month) or \
                        (data_escolhida.year == data_criacao.year and data_escolhida.month == data_criacao.month)
            dias_passados = abs((data_escolhida - data_ag).days)
            dias_desde_criacao = abs((data_escolhida - data_criacao).days)

            if mesmo_mes or dias_passados < 30 or dias_desde_criacao < 30:
                fmt_ultimo = data_ag.strftime("%d/%m/%Y")
                data_permitida = data_ag + timedelta(days=30)
                fmt_permitida = data_permitida.strftime("%d/%m/%Y")
                raise HTTPException(
                    status_code=400,
                    detail=f"Você já possui um agendamento de máquina agrícola realizado em {fmt_ultimo}. É permitido apenas 1 agendamento por mês (mínimo de 30 dias de intervalo). Você poderá solicitar novamente a partir de {fmt_permitida}."
                )

        senha = generate_ticket_number()
    else:
        senha = generate_ticket_number()

    
    novo_agendamento = Agendamento(
        protocolo=protocolo,
        senha=senha,
        usuario_id=current_user.id,
        secretaria_id=agend.secretaria_id,
        tipo=agend.tipo,
        assunto=agend.assunto,
        motivo=agend.motivo,
        acompanhante=agend.acompanhante,
        cartao_sus=agend.cartao_sus,
        data_hora=agend.data_hora.replace(tzinfo=None), # Preserva o horário escolhido
        criado_em=get_brasilia_time()
    )
    db_sql.add(novo_agendamento)
    db_sql.commit()
    db_sql.refresh(novo_agendamento)

    # Notificar administradores
    dt_fmt = novo_agendamento.data_hora.strftime("%d/%m/%Y %H:%M") if novo_agendamento.data_hora else ""
    assunto_resumido = (agend.assunto or agend.tipo or "Atendimento")[:45]
    msg = f"COLÔNIA DIGITAL: Novo Agendamento ({assunto_resumido}) para {dt_fmt}. Protocolo: {protocolo}, Senha: {senha}. Verifique o painel!"
    notify_admins_of_new_record(db_sql, novo_agendamento.secretaria_id, msg, extra_context=f"{agend.tipo} {agend.assunto}")

    return novo_agendamento

@router.post("/viagem", response_model=AgendamentoResponse)
def criar_agendamento_viagem(
    secretaria_id: int = Form(...),
    tipo: str = Form(...),
    assunto: str = Form(...),
    motivo: Optional[str] = Form(None),
    acompanhante: Optional[str] = Form(None),
    data_hora: str = Form(...),
    comprovante: Optional[UploadFile] = File(None),
    current_user = Depends(get_current_user),
    db_sql: Session = Depends(get_db)):
    
    if getattr(current_user, "tipo_usuario_verificado", "") != "cidadao":
        raise HTTPException(status_code=403, detail="Apenas cidadãos podem criar agendamentos pelo perfil.")
        
    try:
        # Remove qualquer sufixo de timezone para preservar o horário exato escolhido pelo usuário
        import re
        clean_data_hora = re.sub(r'[Zz]$|[+-]\d{2}:\d{2}$', '', data_hora.strip())
        data_obj = datetime.fromisoformat(clean_data_hora)
    except ValueError:
        raise HTTPException(status_code=400, detail="Formato de data inválido. Use ISO 8601.")
        
    # Validação dos campos obrigatórios
    if not assunto or not assunto.strip():
        raise HTTPException(status_code=400, detail="O destino da viagem é obrigatório.")
    if not motivo or not motivo.strip():
        raise HTTPException(status_code=400, detail="O motivo da viagem é obrigatório.")

    # Auto-resolução da Garagem Municipal se secretaria_id omitida ou 0
    if not secretaria_id or secretaria_id == 0:
        sec_gar = db_sql.query(Secretaria).filter(func.lower(Secretaria.nome).like("%garag%")).first()
        if sec_gar:
            secretaria_id = sec_gar.id
        else:
            primeira_sec = db_sql.query(Secretaria).first()
            if primeira_sec:
                secretaria_id = primeira_sec.id

    # Limite de 5 viagens por dia
    data_escolhida = data_obj.date()

    # Validação de antecedência mínima de 10 dias para viagens
    hoje_brasilia = get_brasilia_time().date()
    data_minima = hoje_brasilia + timedelta(days=10)
    if data_escolhida < data_minima:
        fmt_minima = data_minima.strftime("%d/%m/%Y")
        raise HTTPException(
            status_code=400,
            detail=f"As solicitações de viagem devem ser realizadas com antecedência mínima de 10 dias. Para a data de hoje, escolha uma data a partir de {fmt_minima}."
        )

    count = db_sql.query(Agendamento).filter(
        Agendamento.tipo == tipo,
        func.date(Agendamento.data_hora) == data_escolhida
    ).count()
    
    if count >= 5:
        raise HTTPException(status_code=400, detail="Limite diário de 5 viagens atingido para esta data.")

        
    arquivo_path = save_upload_file(comprovante, db_sql) if comprovante else None
    protocolo = generate_protocol()
    senha = generate_ticket_number()

    novo_agendamento = Agendamento(
        protocolo=protocolo,
        senha=senha,
        usuario_id=current_user.id,
        secretaria_id=secretaria_id,
        tipo=tipo,
        assunto=assunto,
        motivo=motivo,
        acompanhante=acompanhante,
        data_hora=data_obj,
        cartao_sus=None, 
        anexo=arquivo_path,
        criado_em=get_brasilia_time()
    )
    db_sql.add(novo_agendamento)
    db_sql.commit()
    db_sql.refresh(novo_agendamento)

    # Notificar administradores
    dt_fmt = data_obj.strftime("%d/%m/%Y %H:%M")
    msg = f"COLÔNIA DIGITAL: Novo Agendamento de Viagem ({assunto}) para {dt_fmt}. Protocolo: {protocolo}, Senha: {senha}. Verifique o painel!"
    notify_admins_of_new_record(db_sql, secretaria_id, msg, extra_context=f"Viagem Garagem Municipal {assunto}")

    return novo_agendamento


@router.post("/concurso", response_model=AgendamentoResponse)
def criar_agendamento_concurso(
    secretaria_id: int = Form(...),
    tipo: str = Form(...),
    assunto: str = Form(...),
    motivo: Optional[str] = Form(None),
    foto: Optional[UploadFile] = File(None),
    pdf: Optional[UploadFile] = File(None),
    cidadao_rg: Optional[UploadFile] = File(None),
    cidadao_cpf: Optional[UploadFile] = File(None),
    cidadao_titulo: Optional[UploadFile] = File(None),
    parceiro_rg_foto: Optional[UploadFile] = File(None),
    parceiro_cpf_foto: Optional[UploadFile] = File(None),
    parceiro_titulo_foto: Optional[UploadFile] = File(None),
    current_user = Depends(get_current_user),
    db_sql: Session = Depends(get_db)
):
    if getattr(current_user, "tipo_usuario_verificado", "") != "cidadao":
        raise HTTPException(status_code=403, detail="Apenas cidadãos podem criar inscrições pelo perfil.")

    # Restrição de casal único no Concurso Pé de Aço
    if assunto and "Pé de Aço" in assunto:
        if not cidadao_rg or not cidadao_rg.filename or not cidadao_cpf or not cidadao_cpf.filename or not cidadao_titulo or not cidadao_titulo.filename:
            raise HTTPException(status_code=400, detail="O envio do seu RG, CPF e Título é obrigatório para a inscrição no Pé de Aço.")
        if not parceiro_rg_foto or not parceiro_rg_foto.filename or not parceiro_cpf_foto or not parceiro_cpf_foto.filename or not parceiro_titulo_foto or not parceiro_titulo_foto.filename:
            raise HTTPException(status_code=400, detail="O envio do RG, CPF e Título do seu parceiro(a) é obrigatório para a inscrição no Pé de Aço.")
        
        import re
        def clean_cpf(c: str) -> str:
            if not c:
                return ""
            return "".join([char for char in c if char.isdigit()])

        cidadao_cpf_str = clean_cpf(current_user.cpf)
        
        parceiro_cpf = ""
        if motivo:
            match_p = re.search(r'CPF Parceiro\(a\):\s*([0-9.-]+)', motivo)
            if match_p:
                parceiro_cpf = clean_cpf(match_p.group(1))

        # Buscar todas as inscrições ativas (não canceladas) no Concurso Pé de Aço
        from app.models.schema import Usuario
        concursos_ativos = db_sql.query(Agendamento).join(Usuario).filter(
            Agendamento.tipo == "Concurso",
            Agendamento.assunto.like("%Pé de Aço%"),
            Agendamento.status != "Cancelado"
        ).all()

        if len(concursos_ativos) >= 50:
            raise HTTPException(
                status_code=400,
                detail="LIMITE DE INSCRIÇÕES JÁ FEITAS!"
            )

        for c_ativo in concursos_ativos:
            c_cidadao_cpf = clean_cpf(c_ativo.usuario.cpf if c_ativo.usuario else "")
            
            c_parceiro_cpf = ""
            if c_ativo.motivo:
                match_c = re.search(r'CPF Parceiro\(a\):\s*([0-9.-]+)', c_ativo.motivo)
                if match_c:
                    c_parceiro_cpf = clean_cpf(match_c.group(1))

            # Valida duplicidade do CPF do cidadão solicitante
            if cidadao_cpf_str and (cidadao_cpf_str == c_cidadao_cpf or cidadao_cpf_str == c_parceiro_cpf):
                raise HTTPException(
                    status_code=400, 
                    detail="Seu CPF já está inscrito no concurso Pé de Aço (como candidato ou parceiro)."
                )

            # Valida duplicidade do CPF do parceiro
            if parceiro_cpf and (parceiro_cpf == c_cidadao_cpf or parceiro_cpf == c_parceiro_cpf):
                raise HTTPException(
                    status_code=400, 
                    detail="O CPF do seu parceiro já está inscrito no concurso Pé de Aço com outra pessoa."
                )

    # Gerar número de inscrição sequencial crescente (INS-0001, INS-0002, etc.)
    count = db_sql.query(Agendamento).filter(Agendamento.tipo == "Concurso").count()
    senha = f"INS-{count + 1:04d}"

    # Salvar arquivos se existirem
    anexos = []
    if foto and foto.filename:
        anexos.append(save_upload_file(foto, db_sql))
    if pdf and pdf.filename:
        anexos.append(save_upload_file(pdf, db_sql))
        
    if cidadao_rg and cidadao_rg.filename:
        anexos.append(save_upload_file(cidadao_rg, db_sql))
    if cidadao_cpf and cidadao_cpf.filename:
        anexos.append(save_upload_file(cidadao_cpf, db_sql))
    if cidadao_titulo and cidadao_titulo.filename:
        anexos.append(save_upload_file(cidadao_titulo, db_sql))
        
    if parceiro_rg_foto and parceiro_rg_foto.filename:
        anexos.append(save_upload_file(parceiro_rg_foto, db_sql))
    if parceiro_cpf_foto and parceiro_cpf_foto.filename:
        anexos.append(save_upload_file(parceiro_cpf_foto, db_sql))
    if parceiro_titulo_foto and parceiro_titulo_foto.filename:
        anexos.append(save_upload_file(parceiro_titulo_foto, db_sql))
    
    anexo_str = ",".join(anexos) if anexos else None

    protocolo = generate_protocol()
    data_hora_atual = get_brasilia_time()

    # SAFEGUARD: Forçar concursos para a Secretaria de Cultura e Esporte
    cultura_sec = db_sql.query(Secretaria).filter(
        func.upper(Secretaria.nome).like('%CULTURA%ESPORTE%')
    ).first()
    if cultura_sec:
        secretaria_id = cultura_sec.id
    
    novo_agendamento = Agendamento(
        protocolo=protocolo,
        senha=senha,
        usuario_id=current_user.id,
        secretaria_id=secretaria_id,
        tipo=tipo,
        assunto=assunto[:200] if assunto else "",
        motivo=motivo if motivo else "",
        data_hora=data_hora_atual,
        anexo=anexo_str,
        criado_em=data_hora_atual
    )
    db_sql.add(novo_agendamento)
    db_sql.commit()
    db_sql.refresh(novo_agendamento)

    # Notificar administradores
    assunto_curto = (assunto or "Concurso")[:40]
    msg = f"COLÔNIA DIGITAL: Nova Inscrição de Concurso ({assunto_curto}) solicitada. Protocolo: {protocolo}, Inscrição: {senha}. Verifique o painel!"
    notify_admins_of_new_record(db_sql, secretaria_id, msg, extra_context=f"Concurso Cultura Esporte {assunto}")

    novo_agendamento.usuario_nome = current_user.nome
    novo_agendamento.usuario_endereco = getattr(current_user, 'endereco', "")
    return novo_agendamento


@router.get("", response_model=List[AgendamentoResponse])
def listar_meus_agendamentos(current_user = Depends(get_current_user), db_sql: Session = Depends(get_db)):
    role = current_user.tipo_usuario_verificado
    query = db_sql.query(Agendamento).options(joinedload(Agendamento.usuario))

    if role == "cidadao":
        results = query.filter(Agendamento.usuario_id == current_user.id).order_by(Agendamento.data_hora.desc()).all()
    elif role in ["admin", "subadmin"]:
        sec_id = current_user.secretaria_id
        user_email = (getattr(current_user, 'email', '') or '').lower().strip()
        is_garagem_user = (sec_id == 24) or (user_email == 'sbarros.joaolucas@gmail.com')
        is_bolsa_user = (sec_id == 22) or (user_email in ['eduardofandrade97@gmail.com', 'davylavianaa@gmail.com'])
        if not is_garagem_user and sec_id:
            sec = db_sql.query(Secretaria).filter(Secretaria.id == sec_id).first()
            if sec and "garagem" in sec.nome.lower():
                is_garagem_user = True
            if sec and any(k in sec.nome.lower() for k in ["assist", "social", "bolsa"]):
                is_bolsa_user = True

        if is_garagem_user:
            # João Lucas / Garagem Municipal é responsável por todos os agendamentos de viagem e da Garagem
            results = query.filter(
                or_(
                    Agendamento.secretaria_id == 24,
                    Agendamento.secretaria_id == sec_id,
                    Agendamento.tipo.ilike("%viagem%"),
                    Agendamento.assunto.ilike("%viagem%")
                )
            ).order_by(Agendamento.data_hora.desc()).all()
        elif is_bolsa_user:
            # Eduardo e Dávyla / Assistência Social são responsáveis pelos agendamentos do Bolsa Família e Assistência Social
            results = query.filter(
                or_(
                    Agendamento.secretaria_id == 22,
                    Agendamento.secretaria_id == sec_id,
                    Agendamento.tipo.ilike("%bolsa%"),
                    Agendamento.assunto.ilike("%bolsa%")
                )
            ).order_by(Agendamento.data_hora.desc()).all()
        elif sec_id:
            results = query.filter(Agendamento.secretaria_id == sec_id).order_by(Agendamento.data_hora.desc()).all()
        else:
            # General Admin see all
            results = query.order_by(Agendamento.data_hora.desc()).all()
    else:
        raise HTTPException(status_code=403, detail="Não autorizado.")

    # Populate usuario_nome and usuario_endereco for response
    for r in results:
        r.usuario_nome = r.usuario.nome if r.usuario else f"Cidadão #{r.usuario_id}"
        r.usuario_endereco = r.usuario.endereco if r.usuario else ""
    return results


@router.get("/concurso/camisas")
def obter_quantidade_camisas_concurso(
    current_user = Depends(get_current_admin),
    db_sql: Session = Depends(get_db)
):
    # Permissão: admin geral ou subadmin de cultura/esporte
    if current_user.tipo_usuario_verificado == "subadmin":
        if not current_user.secretaria_id:
            raise HTTPException(status_code=403, detail="Acesso restrito ao administrador de Cultura e Esporte.")
            
        sec = db_sql.query(Secretaria).filter(Secretaria.id == current_user.secretaria_id).first()
        if not sec or not ("CULTURA E ESPORTE" in sec.nome.upper()):
            raise HTTPException(status_code=403, detail="Apenas sub-administradores da Secretaria de Cultura e Esporte podem ver o resumo de camisas.")

    # Buscar todos agendamentos do tipo "Concurso" do "Pé de Aço"
    concursos = db_sql.query(Agendamento).filter(
        Agendamento.tipo == "Concurso",
        Agendamento.assunto.like("%Pé de Aço%")
    ).all()

    total_inscritos = len(concursos)
    # Filtrar ativos (status != "Cancelado") para contagem das camisas
    concursos_ativos = [c for c in concursos if c.status != "Cancelado"]
    total_ativos = len(concursos_ativos)

    inscritos_camisas = {"P": 0, "M": 0, "G": 0, "GG": 0}
    parceiros_camisas = {"P": 0, "M": 0, "G": 0, "GG": 0}

    import re
    for c in concursos_ativos:
        assunto = c.assunto or ""
        parts = [p.strip() for p in assunto.split("|")]
        participant_size = None
        partner_size = None
        
        for part in parts:
            if "Camisa Parceiro" in part or "Camisa do Parceiro" in part:
                match_val = re.search(r':\s*(P|M|G|GG)\b', part, re.IGNORECASE)
                if match_val:
                    partner_size = match_val.group(1).upper()
            elif "Camisa" in part:
                match_val = re.search(r':\s*(P|M|G|GG)\b', part, re.IGNORECASE)
                if match_val:
                    participant_size = match_val.group(1).upper()
        
        # Regex fallbacks
        if not participant_size:
            match = re.search(r'(?<!Parceiro\(a\))\bCamisa:\s*(P|M|G|GG)\b', assunto, re.IGNORECASE)
            if match:
                participant_size = match.group(1).upper()
        
        if not partner_size:
            match = re.search(r'Camisa\s+Parceiro\(?a?\)?:\s*(P|M|G|GG)\b', assunto, re.IGNORECASE)
            if match:
                partner_size = match.group(1).upper()

        if participant_size in inscritos_camisas:
            inscritos_camisas[participant_size] += 1
        if partner_size in parceiros_camisas:
            parceiros_camisas[partner_size] += 1

    return {
        "total_inscritos": total_inscritos,
        "total_ativos": total_ativos,
        "inscritos_camisas": inscritos_camisas,
        "parceiros_camisas": parceiros_camisas
    }


@router.get("/{agend_id}", response_model=AgendamentoResponse)
def obter_agendamento(agend_id: int, current_user = Depends(get_current_user), db_sql: Session = Depends(get_db)):
    agend = db_sql.query(Agendamento).options(joinedload(Agendamento.usuario)).filter(Agendamento.id == agend_id).first()
    if not agend:
        raise HTTPException(status_code=404, detail="Agendamento não encontrado.")
    
    # Check access
    t_verificado = getattr(current_user, "tipo_usuario_verificado", "")
    if t_verificado == "cidadao" and agend.usuario_id != current_user.id:
        raise HTTPException(status_code=403, detail="Acesso negado.")
    
    sec_id = getattr(current_user, "secretaria_id", None)
    user_email = (getattr(current_user, 'email', '') or '').lower().strip()
    is_viagem_agend = (agend.tipo and "viagem" in agend.tipo.lower()) or (agend.assunto and "viagem" in agend.assunto.lower())
    is_garagem_user = (sec_id == 24) or (user_email == "sbarros.joaolucas@gmail.com")
    is_bolsa_agend = (agend.tipo and "bolsa" in agend.tipo.lower()) or (agend.assunto and "bolsa" in agend.assunto.lower())
    is_bolsa_user = (sec_id == 22) or (user_email in ["eduardofandrade97@gmail.com", "davylavianaa@gmail.com"])
    if not is_garagem_user and sec_id:
        sec = db_sql.query(Secretaria).filter(Secretaria.id == sec_id).first()
        if sec and "garagem" in sec.nome.lower():
            is_garagem_user = True
        if sec and any(k in sec.nome.lower() for k in ["assist", "social", "bolsa"]):
            is_bolsa_user = True

    if sec_id and agend.secretaria_id != sec_id:
        # Se for agendamento de viagem (Garagem) ou Bolsa Família (Assistência Social), permite o acesso aos respectivos responsáveis
        if not ((is_viagem_agend and is_garagem_user) or (is_bolsa_agend and is_bolsa_user)):
            raise HTTPException(status_code=403, detail="Acesso negado.")

    agend.usuario_nome = agend.usuario.nome if agend.usuario else f"Cidadão #{agend.usuario_id}"
    agend.usuario_endereco = agend.usuario.endereco if agend.usuario else ""
    return agend

@router.patch("/{agend_id}/status")
def atualizar_status(
    agend_id: int,
    status: str,
    motivo_recusa: Optional[str] = None,
    current_user = Depends(get_current_admin),
    db_sql: Session = Depends(get_db)
):
    status_map = {
        "confirmado": "Confirmado",
        "cancelado": "Cancelado",
        "recusado": "Recusado",
        "pendente": "Pendente"
    }
    status_clean = status_map.get((status or "").strip().lower())
    if not status_clean:
        raise HTTPException(status_code=400, detail="Status inválido.")
        
    agendamento = db_sql.query(Agendamento).options(joinedload(Agendamento.usuario)).filter(Agendamento.id == agend_id).first()
    if not agendamento:
        raise HTTPException(status_code=404, detail="Agendamento não encontrado.")
    
    # Permission check for subadmin
    if current_user.tipo_usuario_verificado == "subadmin":
        user_email = (getattr(current_user, 'email', '') or '').lower().strip()
        is_viagem_agend = (agendamento.tipo and "viagem" in agendamento.tipo.lower()) or (agendamento.assunto and "viagem" in agendamento.assunto.lower())
        is_garagem_user = (current_user.secretaria_id == 24) or (user_email == "sbarros.joaolucas@gmail.com")
        is_bolsa_agend = (agendamento.tipo and "bolsa" in agendamento.tipo.lower()) or (agendamento.assunto and "bolsa" in agendamento.assunto.lower())
        is_bolsa_user = (current_user.secretaria_id == 22) or (user_email in ["eduardofandrade97@gmail.com", "davylavianaa@gmail.com"])
        if not is_garagem_user and current_user.secretaria_id:
            sec = db_sql.query(Secretaria).filter(Secretaria.id == current_user.secretaria_id).first()
            if sec and "garagem" in sec.nome.lower():
                is_garagem_user = True
            if sec and any(k in sec.nome.lower() for k in ["assist", "social", "bolsa"]):
                is_bolsa_user = True

        if is_viagem_agend and is_garagem_user:
            # Sub-administrador João Lucas ou responsável pela Garagem tem permissão total para confirmar viagem!
            if not agendamento.secretaria_id or agendamento.secretaria_id != 24:
                agendamento.secretaria_id = 24
        elif is_bolsa_agend and is_bolsa_user:
            # Sub-administradores Eduardo e Dávyla têm permissão total para confirmar/recusar agendamentos do Bolsa Família!
            if not agendamento.secretaria_id or agendamento.secretaria_id != 22:
                agendamento.secretaria_id = 22
        elif current_user.secretaria_id and agendamento.secretaria_id and agendamento.secretaria_id != current_user.secretaria_id:
            raise HTTPException(status_code=403, detail="Agendamento pertence a outra secretaria.")
            
    old_status = agendamento.status or "Pendente"
    agendamento.status = status_clean
    if motivo_recusa is not None and motivo_recusa.strip():
        agendamento.motivo_recusa = motivo_recusa.strip()
    elif status_clean == "Confirmado":
        agendamento.motivo_recusa = None
    
    # Pega as informações do usuário e monta a mensagem ANTES do commit (evita expiração de sessão SQLAlchemy)
    cidadao = agendamento.usuario
    if not cidadao and agendamento.usuario_id:
        cidadao = db_sql.query(Usuario).filter(Usuario.id == agendamento.usuario_id).first()

    phones_to_send = []
    if cidadao:
        seen_digits = set()
        for raw_phone in [getattr(cidadao, "whatsapp", None), getattr(cidadao, "telefone", None)]:
            if raw_phone:
                digits = "".join(filter(str.isdigit, str(raw_phone)))
                if len(digits) >= 10 and digits not in seen_digits:
                    seen_digits.add(digits)
                    phones_to_send.append(raw_phone)

    sms_msg = None
    if phones_to_send:
        dt_str = agendamento.data_hora.strftime("%d/%m/%Y %H:%M") if agendamento.data_hora else ""
        assunto_msg = agendamento.assunto or agendamento.tipo or "Atendimento"
        if status_clean == "Confirmado":
            is_garagem = (agendamento.secretaria_id == 24) or \
                         (agendamento.tipo and "viagem" in agendamento.tipo.lower()) or \
                         (agendamento.assunto and "viagem" in agendamento.assunto.lower())
            if not is_garagem and agendamento.secretaria_id:
                sec = db_sql.query(Secretaria).filter(Secretaria.id == agendamento.secretaria_id).first()
                if sec and "garagem" in sec.nome.lower():
                    is_garagem = True

            sms_msg = get_confirmed_message(
                assunto_msg,
                dt_str,
                is_garagem=is_garagem,
                protocolo=agendamento.protocolo,
                senha=agendamento.senha
            )
        elif status_clean == "Recusado":
            sms_msg = get_refused_message(assunto_msg, motivo_recusa=agendamento.motivo_recusa)
        elif status_clean == "Cancelado" and old_status.lower() != "cancelado":
            if agendamento.motivo_recusa:
                sms_msg = get_refused_message(assunto_msg, motivo_recusa=agendamento.motivo_recusa)
            else:
                sms_msg = get_cancelled_message(assunto_msg)
            
    # Audit log
    try:
        user_name = getattr(current_user, 'nome', '') or getattr(current_user, 'email', '')
        detalhe_motivo = f" (Motivo: {agendamento.motivo_recusa})" if agendamento.motivo_recusa else ""
        log = LogAuditoria(
            usuario_id=current_user.id,
            usuario_tipo=getattr(current_user, 'tipo_usuario_verificado', 'admin'),
            acao="atualizacao_status_agendamento",
            detalhes=f"Status do agendamento #{agendamento.id} ({agendamento.tipo} - {agendamento.protocolo}) alterado de '{old_status}' para '{status_clean}'{detalhe_motivo} por {user_name}"
        )
        db_sql.add(log)
    except Exception as e:
        print(f"Erro ao registrar auditoria: {e}")

    db_sql.commit()
    db_sql.refresh(agendamento)

    # Envia a confirmação ou recusa por SMS ao usuário após salvar o status no banco
    if sms_msg and phones_to_send:
        for phone in phones_to_send:
            send_status_sms(phone, sms_msg)

    return agendamento

CONCURSOS_DOCS_JSON = "uploads/concursos_documentos.json"

def load_concursos_docs():
    import json
    if os.path.exists(CONCURSOS_DOCS_JSON):
        try:
            with open(CONCURSOS_DOCS_JSON, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {
        "Papa-Cuscuz": {
            "regulamento": "documentos/regras_papa_cuscuz.txt",
            "termo": ""
        },
        "Pé de Aço": {
            "regulamento": "documentos/regras_pe_de_aco.txt",
            "termo": ""
        }
    }

def save_concursos_docs(data):
    import json
    with open(CONCURSOS_DOCS_JSON, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=4)

@router.get("/concursos/documentos")
def obter_documentos_concursos():
    return load_concursos_docs()

@router.post("/concursos/documentos")
def fazer_upload_documento_concurso(
    concurso: str = Form(...),
    tipo_documento: str = Form(...),
    arquivo: UploadFile = File(...),
    current_user = Depends(get_current_admin),
    db_sql: Session = Depends(get_db)
):
    if concurso not in ["Papa-Cuscuz", "Pé de Aço"]:
        raise HTTPException(status_code=400, detail="Concurso inválido.")
        
    if tipo_documento not in ["regulamento", "termo"]:
        raise HTTPException(status_code=400, detail="Tipo de documento inválido.")
        
    if current_user.tipo_usuario_verificado == "subadmin":
        if not current_user.secretaria_id:
            raise HTTPException(status_code=403, detail="Acesso restrito ao administrador de Cultura e Esporte.")
            
        sec = db_sql.query(Secretaria).filter(Secretaria.id == current_user.secretaria_id).first()
        if not sec or not ("CULTURA E ESPORTE" in sec.nome.upper()):
            raise HTTPException(status_code=403, detail="Apenas sub-administradores da Secretaria de Cultura e Esporte podem atualizar documentos de concursos.")

    path = save_upload_file(arquivo, db_sql)
    
    docs = load_concursos_docs()
    if concurso not in docs:
        docs[concurso] = {"regulamento": "", "termo": ""}
    docs[concurso][tipo_documento] = path.replace("\\", "/")
    
    save_concursos_docs(docs)
    
    return {"message": "Documento atualizado com sucesso!", "path": path}

@router.delete("/{agendamento_id}", status_code=status.HTTP_204_NO_CONTENT)
def deletar_agendamento(agendamento_id: int, current_admin = Depends(get_general_admin), db_sql: Session = Depends(get_db)):
    """Deleta um agendamento ou inscrição no concurso. Apenas o administrador geral."""
    from app.models.schema import LogAuditoria
    
    ag = db_sql.query(Agendamento).filter(Agendamento.id == agendamento_id).first()
    if not ag:
        raise HTTPException(status_code=404, detail="Agendamento/Inscrição não encontrado.")
    
    protocolo = ag.protocolo
    tipo = ag.tipo
    
    db_sql.delete(ag)
    
    log = LogAuditoria(
        usuario_id=current_admin.id,
        usuario_tipo="admin",
        acao="delete_agendamento",
        detalhes=f"Deletado {tipo} protocolo {protocolo}"
    )
    db_sql.add(log)
    db_sql.commit()
    
    return Response(status_code=status.HTTP_204_NO_CONTENT)

from pydantic import BaseModel

class AvaliacaoAgendamentoSchema(BaseModel):
    nota: int
    comentario: Optional[str] = None

@router.post("/{id}/avaliar")
async def avaliar_agendamento(
    id: int, 
    data: AvaliacaoAgendamentoSchema,
    current_user = Depends(get_current_user),
    db_sql: Session = Depends(get_db)
):
    try:
        agendamento = db_sql.query(Agendamento).filter(Agendamento.id == id, Agendamento.usuario_id == current_user.id).first()
        if not agendamento:
            raise HTTPException(status_code=404, detail="Agendamento não encontrado.")
            
        if agendamento.status.lower() not in ["resolvido", "concluído", "concluido", "confirmado"]:
            raise HTTPException(status_code=400, detail="Apenas agendamentos concluídos podem ser avaliados.")
            
        if agendamento.avaliacao_nota is not None:
            raise HTTPException(status_code=400, detail="Esta solicitação já foi avaliada.")
            
        if not (1 <= data.nota <= 5):
            raise HTTPException(status_code=400, detail="Nota deve ser de 1 a 5.")
            
        setattr(agendamento, 'avaliacao_nota', data.nota)
        setattr(agendamento, 'avaliacao_comentario', data.comentario)
        db_sql.commit()
        return {"message": "Avaliação enviada com sucesso"}
    except HTTPException as he:
        raise he
    except Exception as e:
        db_sql.rollback()
        raise HTTPException(status_code=500, detail=str(e))
