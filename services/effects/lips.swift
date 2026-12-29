import AVFoundation
import Vision
import Foundation

let url=URL(fileURLWithPath:CommandLine.arguments[1])
let asset=AVURLAsset(url:url)
let reader=try AVAssetReader(asset:asset)
let track=asset.tracks(withMediaType:.video)[0]
let stream=AVAssetReaderTrackOutput(track:track,outputSettings:[kCVPixelBufferPixelFormatTypeKey as String:kCVPixelFormatType_32BGRA])
reader.add(stream)
reader.startReading()
print("time,x,y,width,gap")
while let sample=stream.copyNextSampleBuffer(){
    autoreleasepool {
        let t=CMSampleBufferGetPresentationTimeStamp(sample).seconds
        guard let pixel=CMSampleBufferGetImageBuffer(sample) else{return}
        let request=VNDetectFaceLandmarksRequest()
        try? VNImageRequestHandler(cvPixelBuffer:pixel,options:[:]).perform([request])
        guard let face=request.results?.max(by:{$0.boundingBox.width<$1.boundingBox.width}), let inner=face.landmarks?.innerLips else {return}
        let pts=inner.pointsInImage(imageSize:CGSize(width:CVPixelBufferGetWidth(pixel),height:CVPixelBufferGetHeight(pixel)))
        guard pts.count>3 else{return}
        let xs=pts.map{$0.x},ys=pts.map{$0.y}
        let x=(xs.max()!+xs.min()!)/2
        let y=(ys.max()!+ys.min()!)/2
        let gap=ys.max()!-ys.min()!
        print(String(format:"%.3f,%.2f,%.2f,%.2f,%.2f",t,x,CGFloat(CVPixelBufferGetHeight(pixel))-y,xs.max()!-xs.min()!,gap))
    }
}
