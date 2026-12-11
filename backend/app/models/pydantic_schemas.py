from pydantic import BaseModel, EmailStr, ConfigDict
from typing import Optional, List, Any
from datetime import datetime
from .schema import TipoUsuario, StatusOcorrencia, StatusUsuario

class UsuarioBase(BaseModel):
    nome: str
    cpf: str
    email: EmailStr
    telefone: Optional[str] = None
    whatsapp: Optional[str] = None
    endereco: Optional[str] = None
    foto_perfil: Optional[str] = None
    genero: Optional[str] = None

class UsuarioCreate(UsuarioBase):
    senha: str

class UsuarioLogin(BaseModel):
    email: EmailStr
    senha: str

class UsuarioResponse(UsuarioBase):
    id: int # Postgres uses integers by default in our model
    tipo_usuario: str
    status: str
    secretaria_id: Optional[int] = None
    secretaria_nome: Optional[str] = None
    botao_panico_autorizado: int
    model_config = ConfigDict(from_attributes=True)

class Token(BaseModel):
    access_token: str
    token_type: str

class TokenData(BaseModel):
    email: Optional[str] = None
    type: Optional[str] = None

class OcorrenciaBase(BaseModel):
    titulo: Optional[str] = None
    descricao: Optional[str] = None
    rua: Optional[str] = None
    ponto_referencia: Optional[str] = None
    secretaria_id: Optional[int] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None

class OcorrenciaCreate(OcorrenciaBase):
    pass # foto and video are handled via Form data in endpoints

class RespostaResponse(BaseModel):
    id: int
    mensagem: str
    data: datetime
    admin_id: Optional[int] = None
    model_config = ConfigDict(from_attributes=True)

class FichaPolicialResponse(BaseModel):
    id: int
    ocorrencia_id: int
    data_fato: Optional[str] = None
    hora_fato: Optional[str] = None
    hora_registro: Optional[str] = None
    tipo_ocorrencia: Optional[str] = None
    tipo_ocorrencia_outro: Optional[str] = None
    vitima_nome: Optional[str] = None
    vitima_cpf_rg: Optional[str] = None
    vitima_data_nascimento: Optional[str] = None
    vitima_endereco: Optional[str] = None
    vitima_telefone: Optional[str] = None
    suspeito_nome: Optional[str] = None
    suspeito_apelido: Optional[str] = None
    suspeito_cpf_rg: Optional[str] = None
    suspeito_data_nascimento: Optional[str] = None
    suspeito_endereco: Optional[str] = None
    suspeito_caracteristicas: Optional[str] = None
    objetos_envolvidos: Optional[str] = None
    descricao_detalhada: Optional[str] = None
    uso_algemas: Optional[str] = None
    uso_algemas_justificativa: Optional[str] = None
    emprego_forca: Optional[str] = None
    emprego_forca_tipo: Optional[str] = None
    emprego_forca_justificativa: Optional[str] = None
    providencias_gcm: Optional[str] = None
    agentes_envolvidos: Optional[str] = None
    viatura: Optional[str] = None
    encaminhamento: Optional[str] = None
    agente_responsavel: Optional[str] = None
    comandante_geral: Optional[str] = None
    model_config = ConfigDict(from_attributes=True)

class FichaConselhoTutelarResponse(BaseModel):
    id: int
    ocorrencia_id: int
    data_atendimento: Optional[str] = None
    hora_atendimento: Optional[str] = None
    origem_denuncia: Optional[str] = None
    tipo_violacao: Optional[str] = None
    tipo_violacao_outro: Optional[str] = None
    crianca_nome: Optional[str] = None
    crianca_data_nascimento: Optional[str] = None
    crianca_idade: Optional[str] = None
    crianca_sexo: Optional[str] = None
    crianca_escola: Optional[str] = None
    crianca_endereco: Optional[str] = None
    responsavel_nome: Optional[str] = None
    responsavel_parentesco: Optional[str] = None
    responsavel_cpf_rg: Optional[str] = None
    responsavel_telefone: Optional[str] = None
    responsavel_endereco: Optional[str] = None
    agressor_nome: Optional[str] = None
    agressor_vinculo: Optional[str] = None
    agressor_cpf_rg: Optional[str] = None
    agressor_endereco: Optional[str] = None
    relato_situacao: Optional[str] = None
    medidas_aplicadas: Optional[str] = None
    encaminhamento: Optional[str] = None
    conselheiro_responsavel: Optional[str] = None
    conselheiros_apoio: Optional[str] = None
    coordenacao_ct: Optional[str] = None
    model_config = ConfigDict(from_attributes=True)

class OcorrenciaResponse(OcorrenciaBase):
    id: Optional[int] = None
    protocolo: Optional[str] = None
    foto: Optional[str] = None
    video: Optional[str] = None
    documento: Optional[str] = None
    foto_resolucao: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    status: Optional[str] = None
    data: Optional[datetime] = None
    usuario_id: Optional[int] = None
    usuario_nome: Optional[str] = None
    secretaria_nome: Optional[str] = None
    respostas: Optional[List[RespostaResponse]] = []
    ficha_policial: Optional[FichaPolicialResponse] = None
    ficha_conselho_tutelar: Optional[FichaConselhoTutelarResponse] = None
    model_config = ConfigDict(from_attributes=True)

class LogAuditoriaBase(BaseModel):
    usuario_id: int
    usuario_tipo: str
    acao: str
    detalhes: str

class LogAuditoriaResponse(LogAuditoriaBase):
    id: int
    data: datetime
    model_config = ConfigDict(from_attributes=True)

class LogAvisoEnvioResponse(BaseModel):
    id: int
    aviso_id: int
    nome_destinatario: str
    telefone: str
    tipo_usuario: str
    sucesso: int
    data_envio: datetime
    model_config = ConfigDict(from_attributes=True)

class ChatIARequest(BaseModel):
    mensagem: str

class ChatIAResponse(BaseModel):
    resposta: str

class AdminSecretariaCreate(BaseModel):
    nome: str
    cpf: str
    email: EmailStr
    telefone: Optional[str] = None
    senha: str
    secretaria_id: int

class AdminSecretariaResponse(BaseModel):
    id: int
    nome: str
    email: EmailStr
    telefone: Optional[str] = None
    secretaria_id: int
    status: str = "Ativo"
    tipo_usuario: str = "subadmin"
    foto_perfil: Optional[str] = None
    model_config = ConfigDict(from_attributes=True)



class AgendamentoBase(BaseModel):
    secretaria_id: Optional[int] = None
    tipo: str
    assunto: Optional[str] = "Agendamento"
    motivo: Optional[str] = None
    acompanhante: Optional[str] = None
    cartao_sus: Optional[str] = None
    data_hora: datetime

class AgendamentoCreate(AgendamentoBase):
    pass

class AgendamentoResponse(AgendamentoBase):
    id: int
    protocolo: Optional[str] = None
    senha: Optional[str] = None
    usuario_id: int
    usuario_nome: Optional[str] = None
    usuario_endereco: Optional[str] = None
    status: str
    motivo_recusa: Optional[str] = None
    anexo: Optional[str] = None
    cartao_sus: Optional[str] = None
    criado_em: datetime
    model_config = ConfigDict(from_attributes=True)
class AdminPasswordUpdate(BaseModel):
    user_id: Any
    source: str # 'usuario' or 'subadmin'
    new_password: str

class ForgotPasswordRequest(BaseModel):
    identifier: str
    method: str # 'email' or 'sms'

class ChangePasswordRequest(BaseModel):
    senha_atual: str
    nova_senha: str

class UpdateNameRequest(BaseModel):
    nome: str

class UpdateAddressRequest(BaseModel):
    endereco: str

class UpdatePhoneRequest(BaseModel):
    telefone: str

class AvisoBase(BaseModel):
    titulo: str
    mensagem: str
    tipo: str = "info"

class AvisoCreate(AvisoBase):
    pass

class AvisoResponse(AvisoBase):
    id: int
    ativo: int
    data_criacao: datetime
    autor_id: Optional[int] = None
    destinatarios_alcancados: Optional[int] = 0
    model_config = ConfigDict(from_attributes=True)
