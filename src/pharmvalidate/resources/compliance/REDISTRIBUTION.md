# PharmValidate: uso, modificação e redistribuição

Autor e inventor: Adriano Marques Gonçalves - UNIARA.

## Código próprio: MIT

O código original, a documentação original e o ícone original do PharmValidate
são disponibilizados sob MIT. É permitido usar, estudar, modificar, distribuir
e comercializar esses materiais, preservando o aviso de copyright e a licença.
Não há condição adicional de uso exclusivamente acadêmico ou não comercial.
O texto integral e a exclusão de garantias estão em LICENSE. Essa licença não
substitui as licenças de bibliotecas, fontes, dados ou outros materiais de terceiros.

## Terceiros: preservar os termos originais

THIRD_PARTY_LICENSES.txt contém os avisos e textos coletados. Inventário e SBOM
registram versões; classificar metadados não prova a conformidade de todos os
arquivos nativos. As alternativas mais permissivas verificadas são selecionadas
sem apagar os textos originais: packaging 24.2 permite BSD-2-Clause;
python-dateutil 2.9.0.post0 permite BSD-3-Clause para todo o seu código.
As escolhas só valem para versões e textos efetivamente verificados.

Matplotlib, SciPy, pandas e ReportLab incluem materiais com termos adicionais.
Não devem ser rotulados integralmente como MIT ou BSD apenas pelo nome do pacote.
Fontes, bibliotecas numéricas e componentes nativos exigem revisão própria.

## Qt/PySide6: alternativa LGPL

O perfil seleciona LGPL-3.0-only, quando oferecida pelo módulo Qt/PySide6,
em vez de uma licença comercial ou de impor GPL ao código original da aplicação.
Qt é copyright The Qt Company Ltd. e demais contribuidores. Seu uso e as partes
cobertas permanecem sujeitos à LGPL; cópias da LGPLv3 e GPLv3 são preservadas
nos avisos de terceiros. Componentes Qt com outras licenças conservam seus termos.

O PharmValidate não restringe a modificação das bibliotecas LGPL nem a engenharia
reversa necessária para depurar essas modificações. Não exige chave própria ou
aprovação do autor para executar uma biblioteca modificada compatível.

### Substituir bibliotecas compartilhadas

1. Feche o programa e copie a pasta instalada antes de experimentar.
2. Windows: localize as DLLs na árvore `_internal`, incluindo `_internal/PySide6`.
   Substitua o conjunto compatível de bibliotecas, plugins e bindings, mantendo
   arquitetura x86-64 e ABI correspondente. Não altere DLLs globais do Windows.
3. Linux: copie o AppImage para uma pasta vazia e execute
   `chmod +x PharmValidate.AppImage` e `./PharmValidate.AppImage --appimage-extract`.
   Na árvore extraída `squashfs-root`, localize as bibliotecas sob
   `usr/bin/PharmValidate/_internal`. Preserve links simbólicos e permissões.
   Mantenha coerentes eventuais cópias na raiz `_internal` e em `PySide6/Qt/lib`.
   Após substituir
   o conjunto compatível, execute `./squashfs-root/AppRun`. Não é necessário
   modificar o AppImage original; confirme os caminhos na árvore da sua versão.
4. Verifique inicialização, testes e análises com o conjunto modificado.
   Compatibilidade de ABI não garante equivalência científica.

### Fontes e reprodução

Scripts do PharmValidate: `packaging/` e `scripts/`; dependências: `uv.lock`.
O distribuidor deve fornecer aos destinatários acesso ao código-fonte
correspondente e às informações de construção exigidas pelas licenças,
inclusive alterações nas bibliotecas, se houver. Um repositório privado não
dispensa essas obrigações com os destinatários.

Origens oficiais da versão 6.11.2 examinada:

- PySide6/Shiboken: https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.11.2-src/
- Qt: https://download.qt.io/official_releases/qt/6.11/6.11.2/
- LGPL Qt: https://doc.qt.io/qt-6/lgpl.html
- Terceiros Qt for Python: https://doc.qt.io/qtforpython-6/licenses.html
- Obrigações: https://www.qt.io/development/open-source-lgpl-obligations

Esses endereços identificam origens, não comprovam que todos os materiais de um
instalável já foram fornecidos. Cada publicação deve registrar o que foi entregue.

## Aprovação da publicação

O perfil exclui o teclado virtual Qt e GNU Readline, desnecessários à aplicação.
Verifique essa exclusão no instalável reconstruído: filtros não alteram binários
antigos. Remover componentes GPL opcionais não aprova automaticamente os demais.

A revisão final deve corresponder ao commit e aos hashes de ambos os instaláveis.
Este documento explica escolhas e direitos; não inventa aprovação humana,
licença comercial, garantia jurídica ou certificação.
