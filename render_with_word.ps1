$inputPath = 'D:\Agents\Finance-ai\Finwise_Project_Report.docx'
$outputPath = 'D:\Agents\Finance-ai\report_render\Finwise_Project_Report.pdf'

New-Item -ItemType Directory -Force -Path 'D:\Agents\Finance-ai\report_render' | Out-Null
$word = New-Object -ComObject Word.Application
try {
    $word.Visible = $false
    $document = $word.Documents.Open($inputPath, $false, $true)
    $document.ExportAsFixedFormat($outputPath, 17)
    $document.Close()
}
finally {
    $word.Quit()
}
