"""One capability summary shared by the workspace and About dialog."""

from PySide6.QtWidgets import QTextBrowser, QWidget

from pharmvalidate.version import __version__

CAPABILITIES = """
<h1>PharmValidate</h1>
<p><b>Autor e inventor: Adriano Marques Gonçalves - UNIARA</b></p>
<p>Preparação molecular, auditoria de dados e validação reprodutível de resultados
de triagem farmacofórica. Ferramentas podem ser usadas separadamente.</p>
<h2>O que o software faz</h2>
<ul>
<li><b>Projetos:</b> criação, salvamento, histórico de análises, reabertura,
duplicação, retomada de tarefas e cópia portátil.</li>
<li><b>Moléculas:</b> leitura de estruturas e SMILES, conversão, preparação e
geração de conformadores com controle de qualidade e rastreabilidade.</li>
<li><b>Dados:</b> importação de planilhas, mapeamento explícito de colunas/classes,
auditoria de inconsistências, seleção de ativos por potência e diversidade.</li>
<li><b>Decoys e scaffolds:</b> balanço de propriedades, similaridade estrutural,
famílias de esqueletos e sobreposição entre classes, com avisos e exclusões.</li>
<li><b>Resultados farmacofóricos:</b> importação CrossMiner ou genérica, direção
explícita do score e distinção entre no-hit, falha e valor ausente.</li>
<li><b>Validação:</b> ROC/AUC, precisão-revocação/AP, enriquecimento, BEDROC,
bootstrap, intervalos, limiares e matriz de confusão. Núcleo inclui comparação
estatística de modelos e correção de comparações múltiplas.</li>
<li><b>Figuras:</b> edição estética da curva ROC, fontes, eixos, cores, dimensões
e resolução; exportação vetorial/raster, dados e documento editável.</li>
<li><b>Relatórios:</b> PDF, HTML autocontido, planilhas, métodos e evidência
estruturada. Operações também disponíveis via CLI, conforme cada comando.</li>
</ul>
<h2>Interpretação e limites</h2>
<p>Resultados dependem dos dados e protocolos fornecidos. Conformadores da mesma
molécula não são amostras independentes. Sobreposição de scaffolds não prova
vazamento; ausência de sobreposição não prova generalização. Scores não são
invertidos automaticamente. O software não executa motores proprietários de
triagem e não substitui validação experimental nem certificação clínica.</p>
<p>Código próprio sob MIT. Dependências mantêm suas licenças e obrigações;
aprovação técnica não equivale à liberação de redistribuição de terceiros.
Consulte Ajuda → licenças e citação para os documentos desta instalação.</p>
"""


def about_widget(parent: QWidget) -> QTextBrowser:
    widget = QTextBrowser(parent)
    widget.setObjectName("aboutCapabilitiesText")
    widget.setAccessibleName("Sobre PharmValidate: funcionalidades e autoria")
    widget.setHtml(CAPABILITIES + f"<p>Versão {__version__}</p>")
    return widget
